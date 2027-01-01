"""Shared NiceGUI bootloader for GUI and web modes."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from sky_claw.app.core.cutover_admission import evaluar_admision
from sky_claw.app.gui import idioma, sky_claw_gui, ventana
from sky_claw.app.gui.controllers.arranque_controller import (
    EtapaDeArranque,
    PuertoNoDisponibleError,
    publicar_etapa,
    publicar_falla,
)
from sky_claw.app.gui.gui_event_adapter import EventType, SkyClawEvent
from sky_claw.app.gui.gui_event_adapter import event_bus as gui_event_bus
from sky_claw.app.gui.sky_claw_gui import get_state, set_app_context, set_runtime_context, setup_app
from sky_claw.app.gui.state import ReactiveStore, get_store
from sky_claw.app.gui.views.forge_dashboard import (
    STORE_KEY_CPU,
    STORE_KEY_ENV,
    STORE_KEY_GPU,
    STORE_KEY_LECTOR_WB315,
    STORE_KEY_RAM,
)
from sky_claw.app.orchestrator.supervisor import SupervisorAgent
from sky_claw.app.security.modo_local_del_pedido import origen_chat_gui
from sky_claw.app_context import AppContext, _resolve_config_path_static, start_full
from sky_claw.config import (
    GUI_EXIT_WATCHDOG_FIRST_CONNECT_SECONDS,
    GUI_EXIT_WATCHDOG_GRACE_SECONDS,
    GUI_WINDOW_CONNECT_SECONDS,
)
from sky_claw.local.auto_detect import run_off_loop
from sky_claw.local.discovery.registry import (
    build_snapshot_tool_env,
    build_tool_path_cfg_keys,
)
from sky_claw.logging_config import correlation_id_var, default_log_dir, install_loop_exception_handler

logger = logging.getLogger("sky_claw")

# P1 §3.2 — bounded LLM call. The GUI shows a snappy error rather than
# hanging on an unresponsive provider.
_GUI_CHAT_TIMEOUT_SECONDS: float = 30.0
_AVISO_ASISTENTE_NO_LISTO = (
    "⚠️ El asistente todavía no está listo. Esperá a que Sky-Claw termine de arrancar y probá de nuevo."
)

# Umbrales del watchdog de cierre. Viven en config.py (convención §3: nada de
# umbrales hardcodeados) y se pueden subir por variable de entorno cuando un
# reconnect legítimo tarda más de la cuenta.
_EXIT_WATCHDOG_GRACE_SECONDS: float = GUI_EXIT_WATCHDOG_GRACE_SECONDS
_EXIT_WATCHDOG_FIRST_CONNECT_SECONDS: float = GUI_EXIT_WATCHDOG_FIRST_CONNECT_SECONDS
_VENTANA_CONEXION_SECONDS: float = GUI_WINDOW_CONNECT_SECONDS

#: Puerto local del chat (``/api/chat`` y ``/ws/ui``).
_PUERTO_API = 8765


def _make_telemetry_store_bridge(store: ReactiveStore):
    """Build a CoreEventBus subscriber that mirrors telemetry into the GUI store.

    Phase 1 ("Panel con datos reales"): ``TelemetryDaemon`` publishes
    ``system.telemetry.*`` Events on the supervisor's CoreEventBus. The GUI,
    however, reads its live vitals/HUD from the reactive store. This bridge
    closes that gap so the panel shows real CPU/RAM/GPU instead of hardcoded
    placeholders. GPU stays ``None`` ("N/D") when unavailable.
    """

    async def _bridge(event) -> None:
        payload = event.payload or {}
        store.set(STORE_KEY_CPU, payload.get("cpu"))
        store.set(STORE_KEY_RAM, payload.get("ram_percent"))
        store.set(STORE_KEY_GPU, payload.get("gpu"))

    return _bridge


def _install_gui_hitl_bridge(ctx: AppContext, store: ReactiveStore) -> None:
    """Route ``tool_execution`` + ``download`` + ``sandbox_promotion`` + ``dyndolod_configuracion_lista`` HITL approvals to the GUI.

    Composes over the AppContext's existing notify closure: ``tool_execution``
    prompts are handled by the GUI — auto-approved when the "Modo local" toggle is
    on, otherwise parked in the store so the page shows an Aprobar/Denegar modal.
    ``download`` prompts (the "Instalar" button — Follow-up C) are also parked in the
    modal but are **never** auto-approved (network egress is always confirmed by
    hand); ídem ``sandbox_promotion`` (T-27b·2: el diff post-run de un sandbox se
    revisa siempre — auto-promover lo vaciaría de sentido). ``dyndolod_configuracion_lista``
    (T5-v2.1) es la confirmación MANUAL mid-run de que el operador terminó de
    configurar la GUI de TexGen/DynDOLOD: se estaciona en el modal igual que las
    demás categorías manuales y **nunca** se auto-aprueba por «Modo local»
    (auto-aprobarla vaciaría la declaración que el gate final verifica).
    Las escrituras de xEdit iniciadas en la GUI siempre esperan el modal.
    Las remotas conservan el canal de aprobación original. Every
    other category still flows to the original (Telegram) closure, and the guard's
    timeout keeps the fail-closed auto-deny when nobody answers.
    """
    from sky_claw.app.gui.controllers.ritual_runner import (
        STORE_KEY_RITUAL_FEEDBACK,
        compose_gui_hitl_lifecycle,
        enqueue_pending_hitl,
        make_gui_hitl_notify,
        ritual_auto_approve_armed,
        ritual_auto_approve_descargas_armed,
        ritual_tab_id,
    )

    guard = ctx.hitl
    if guard is None:
        logger.warning("No HITLGuard on AppContext — GUI ritual approval unavailable")
        return
    if getattr(guard, "_sky_claw_gui_hitl_bridge_installed", False):
        return
    # Wrap (not replace) the original closure so Telegram scope approvals keep
    # working; tool_execution + download are intercepted for the GUI. M-9: el getter
    # lee un ContextVar scoped a la task del dispatch (ritual_auto_approve_armed),
    # no un flag global del store, así que la aprobación automática queda acotada a
    # exactamente la task del ritual que la armó — nunca un tool_execution
    # concurrente de Telegram/LLM/API.
    # P1-7: el bridge estampa en el payload la pestaña que lanzó el Ritual
    # (ritual_tab_id, mismo ContextVar-por-task que el auto-approve), y el panel
    # solo renderiza la suya. Antes cualquier pestaña abierta podía accionar la
    # aprobación de una operación destructiva que no inició. El dueño va en el
    # payload y NO en la clave: los subscribers del store son por clave exacta,
    # así que una clave por pestaña no dispararía el refresh de la página.
    compose_gui_hitl_lifecycle(guard, store)
    original_notify = guard._notify
    guard._notify = make_gui_hitl_notify(
        respond=guard.respond,
        set_pending=lambda payload: enqueue_pending_hitl(store, payload),
        auto_approve_getter=ritual_auto_approve_armed,
        tab_id_getter=ritual_tab_id,
        auto_approve_downloads_getter=ritual_auto_approve_descargas_armed,
        delegate=original_notify,
    )
    guard._sky_claw_gui_hitl_bridge_installed = True

    # T5-v2.1: AppContext ya cablea ``notice_fn`` con el sender de Telegram para
    # que el aviso post-final-MATCH del readiness llegue al chat que recibió el
    # prompt HITL. El puente GUI COMPONE sobre esa superficie (panel + delegate):
    # reemplazarla dejaría a Telegram sin el aviso en modo GUI — el defecto
    # "hermano sin fix" que el AGENTS.md de este repo documenta como clase #1.
    previous_notice = guard.notice_fn

    async def _aviso_de_operador(mensaje: str) -> None:
        """Superficie de AVISOS del guard: panel de feedback del ritual.

        T5-v2.1: el aviso post-final-MATCH del readiness ("podés continuar con
        Start") llega acá; sin esta superficie, el modelo que aprobó el modal no
        recibía señal alguna de que la verificación final terminó. No crea
        pendientes ni botones: es texto para el panel, y el aviso previo
        (Telegram, cableado por AppContext) sigue entregándose por delegación.
        """
        store.set(STORE_KEY_RITUAL_FEEDBACK, {"text": mensaje, "type": "info"})
        if previous_notice is not None:
            await previous_notice(mensaje)

    guard.notice_fn = _aviso_de_operador


async def _publicar_lector_wb315(ctx: AppContext, store: ReactiveStore) -> None:
    """La tarjeta refleja el motor de la sesión sin publicarlo como WRYE_BASH_PATH."""
    from pathlib import Path

    from sky_claw.local.mo2.wb315_externo import comprobar_auxiliar
    from sky_claw.local.mo2.wb315_transaction import fenced_io
    from sky_claw.local.tools.wrye_bash_service import WryeBashPipelineService

    auxiliar = getattr(ctx, "auxiliar_lectura_wb315", None)
    servicio = getattr(ctx, "wrye_bash_service", None)
    estado: bool | None = None
    if isinstance(auxiliar, Path):
        estado = False
        if isinstance(servicio, WryeBashPipelineService):
            try:
                await fenced_io(comprobar_auxiliar, auxiliar)
            except (OSError, ValueError) as exc:
                logger.warning("No se pudo comprobar el auxiliar de listas de WB315 (%s)", type(exc).__name__)
            else:
                estado = True
    store.set(STORE_KEY_LECTOR_WB315, estado)


def _build_environment_scanner(ctx: AppContext):
    """Build an :class:`EnvironmentScanner` seeded from the user's configured paths.

    Reads ``skyrim_path`` plus the tool executables (``loot_exe``/``xedit_exe``/
    ``pandora_exe``) from the on-disk config so setups with manual paths report
    those tools as installed in the Rituales — instead of every tool falling to
    "No instalado" when Skyrim isn't auto-detected (follow-up #2 / #209).

    A config-read failure degrades gracefully to a bare (auto-detect-only)
    scanner; the scan must never block GUI startup.

    MO2: the installation the app already controls (``ctx.mo2.install_root``) wins
    over ``mo2_root`` from the config — the panel must report the same instance the
    rituals operate on (rig MVP 2026-12-07, P15b).
    """
    from sky_claw.config import Config
    from sky_claw.local.discovery.scanner import EnvironmentScanner

    mo2_controlado = getattr(getattr(ctx, "mo2", None), "install_root", None)
    try:
        cfg = Config(ctx.config_path)
    except Exception:
        logger.exception("Could not load config for environment scan; using auto-detect only")
        return EnvironmentScanner(mo2_path=mo2_controlado)

    skyrim_path = (getattr(cfg, "skyrim_path", "") or "").strip() or None
    mo2_path = mo2_controlado or (getattr(cfg, "mo2_root", "") or "").strip() or None
    # Map scanner tool keys (scanner.py tool_defs) → configured exe keys. Blank
    # config values are dropped by the scanner, so pass them through untouched.
    tool_path_cfg_keys = build_tool_path_cfg_keys()
    tool_paths = {key: getattr(cfg, cfg_key, "") for key, cfg_key in tool_path_cfg_keys.items()}
    return EnvironmentScanner(skyrim_path=skyrim_path, tool_paths=tool_paths, mo2_path=mo2_path)


# Variables del resolver para las herramientas descubiertas, incluida ``DYNDLOD_EXE``.
_SNAPSHOT_TOOL_ENV: dict[str, str] = build_snapshot_tool_env()


def _hydrate_tool_env_from_snapshot(snapshot) -> None:
    """Completa las rutas que el dispatcher consulta en el entorno.

    El resolver usa el entorno para las herramientas y para Skyrim y MO2
    cuando el contexto no eligió una instalación. Así un ritual disponible
    por escaneo puede encontrar su ejecutable (#211). ``setdefault`` conserva
    los valores previos del operador. Solo se publican rutas, nunca secretos.
    """
    if snapshot is None:
        return
    skyrim = getattr(snapshot, "skyrim", None)
    skyrim_path = getattr(skyrim, "path", None) if skyrim is not None else None
    if skyrim_path:
        os.environ.setdefault("SKYRIM_PATH", str(skyrim_path))
    # MO2_PATH too: Wrye Bash and DynDOLOD also resolve MO2_PATH (and derive
    # MO2_MODS_PATH = MO2_PATH/mods) from the env, so without this they'd still
    # hit a missing-path error even with the tool exe set.
    mo2 = getattr(snapshot, "mo2", None)
    mo2_path = getattr(mo2, "path", None) if mo2 is not None else None
    if mo2_path:
        os.environ.setdefault("MO2_PATH", str(mo2_path))
    tools = getattr(snapshot, "tools", None) or {}
    for tool_key, env_name in _SNAPSHOT_TOOL_ENV.items():
        info = tools.get(tool_key)
        exe_path = getattr(info, "exe_path", None) if info is not None else None
        if exe_path:
            os.environ.setdefault(env_name, str(exe_path))


async def _run_environment_scan(scanner, store: ReactiveStore) -> None:
    """Run a one-shot environment scan and publish the snapshot to the store.

    Drives the Ritual cards' real Available/No instalado state. A scan failure
    must never crash GUI startup — it is logged and the store key is left unset
    (the cards then show the honest "Verificando…" state).

    The scanner's probes are synchronous filesystem I/O (``Path.exists``,
    ``iterdir``, ``shutil.which``, ``_find_tool``), so awaiting ``scan()`` on the
    NiceGUI loop would block the page + ``/ws/ui`` startup on a slow/unavailable
    drive — and its internal ``wait_for`` timeout can't fire while sync calls
    run. We offload the whole scan onto a daemon worker thread (its own event
    loop) so the UI stays responsive and a blocked filesystem probe cannot
    retain the process after shutdown.
    """
    try:
        snapshot = await run_off_loop(lambda: asyncio.run(scanner.scan()))
    except Exception:
        logger.exception("Environment scan failed; ritual availability stays unknown")
        return
    store.set(STORE_KEY_ENV, snapshot)
    # Bridge the resolved tool paths to the env the dispatcher's resolver reads,
    # so an "available" Ritual can actually run (Codex P1 on #211).
    _hydrate_tool_env_from_snapshot(snapshot)


async def _dispatch_chat_to_router(ctx: AppContext, text: str) -> None:
    """Send a chat turn through ``ctx.router`` and publish the result as a GUI event.

    Wraps the LLM call in ``asyncio.wait_for`` so a hung provider surfaces a
    clean error event in the UI within :data:`_GUI_CHAT_TIMEOUT_SECONDS`
    seconds instead of freezing the logic loop.
    """
    router, session = ctx.router, ctx.session
    if router is None or session is None:
        # Hermano de ``/ws/ui`` y ``/api/chat`` (``web/app.py``), que ya avisan sin mostrar el error interno.
        gui_event_bus.publish(
            SkyClawEvent(
                type=EventType.LLM_RESPONSE,
                data={"response": _AVISO_ASISTENTE_NO_LISTO},
                source="logic_loop",
            )
        )
        return
    try:
        with origen_chat_gui():
            response = await asyncio.wait_for(
                router.chat(text, session, chat_id="gui-session"),
                timeout=_GUI_CHAT_TIMEOUT_SECONDS,
            )
        gui_event_bus.publish(
            SkyClawEvent(
                type=EventType.LLM_RESPONSE,
                data={"response": response},
                source="logic_loop",
            )
        )
    except TimeoutError:
        logger.warning(
            "GUI chat timed out after %.0fs — provider may be unresponsive",
            _GUI_CHAT_TIMEOUT_SECONDS,
        )
        gui_event_bus.publish(
            SkyClawEvent(
                type=EventType.LLM_RESPONSE,
                data={"response": f"⚠️ Timeout: el proveedor no respondió en {_GUI_CHAT_TIMEOUT_SECONDS:.0f}s."},
                source="logic_loop",
            )
        )
    except Exception as e:
        logger.exception("Logic error in chat: %s", e)
        gui_event_bus.publish(
            SkyClawEvent(
                type=EventType.LLM_RESPONSE,
                data={"response": f"⚠️ Error: {type(e).__name__}: {e}"},
                source="logic_loop",
            )
        )


async def _gui_logic_loop(ctx: AppContext) -> None:
    """Process chat messages from the GUI in a background task.

    Reads ``ctx.logic_queue`` items placed by callers that prefer the
    direct-router path (e.g. integration scripts).  The modern GUI chat
    path uses ChatController → EventBus instead; this loop is kept as the
    offline-fallback processor so both paths co-exist.
    """
    consecutive_errors = 0
    while True:
        try:
            # asyncio.Queue → cancelable de forma nativa. No usar
            # ``to_thread(ctx.logic_queue.get)``: bloquearía un worker no-daemon
            # del pool que nadie despierta, congelando el apagado (P0-1).
            item = await ctx.logic_queue.get()
            if not isinstance(item, (tuple, list)) or len(item) < 2:
                logger.warning("Malformed item in logic_queue: %r", item)
                continue
            if item[0] == "chat":
                text = item[1]
                correlation_id_var.set(str(uuid.uuid4()))
                # P1 §3.2 — extracted, timeout-bounded, individually testable.
                await _dispatch_chat_to_router(ctx, text)
                consecutive_errors = 0
        except asyncio.CancelledError:
            # Re-lanzar (no ``break``) para que la task quede realmente
            # cancelled() y el apagado la vea drenada, no completada por azar.
            raise
        except Exception as e:
            consecutive_errors += 1
            backoff = min(2**consecutive_errors, 30)
            logger.exception("GUI logic loop error (backoff=%ds): %s", backoff, e)
            await asyncio.sleep(backoff)


async def _gui_mod_update_loop(ctx: AppContext) -> None:
    """Periodically refresh active-mod count and mod list in the reactive store."""
    from sky_claw.app.gui.state import get_store

    publicados: list[tuple[int | None, str, bool]] | None = None
    while True:
        try:
            if ctx.registry:
                mods_dicts = [mod for mod in await ctx.registry.search_mods("") if mod["installed"]]
                get_state().active_mods.set(sum(1 for mod in mods_dicts if mod["enabled_in_vfs"]))
                # Una lista distinta redibuja la página entera y borra lo que se esté escribiendo. Los datos de Nexus
                # llegan de a tandas durante minutos: se muestran juntos al terminar.
                actuales = [(mod["nexus_id"], mod["name"], mod["enabled_in_vfs"]) for mod in mods_dicts]
                if actuales != publicados or not ctx.completando_mods:
                    get_store().set("mods_list", mods_dicts)
                    publicados = actuales
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.error("Error updating modlist in GUI: %s", exc)
            await asyncio.sleep(5)


def contar_clientes_con_socket_vivo(instances: Mapping[str, Any]) -> int:
    """Cuenta clientes NiceGUI con al menos un socket realmente vivo (ver :func:`sky_claw_gui.cliente_con_socket_vivo`)."""
    return sum(1 for cliente in instances.values() if sky_claw_gui.cliente_con_socket_vivo(cliente))


class ExitWatchdog:
    """Apaga la app cuando el último cliente se va y no vuelve.

    Cierra el círculo del post-mortem del WinError 10048. Las PRs #361→#367
    hicieron que el proceso PUEDA morir limpio; faltaba qué se lo pide. En el
    ``.exe`` no hay nada:

    - ``sky_claw.spec`` compila con ``console=False`` (subsystem
      ``WINDOWS_GUI``): sin consola adjunta no existe ``CTRL_CLOSE_EVENT``, así
      que ``SetConsoleCtrlHandler`` no tiene a qué engancharse.
    - la GUI se ve en un navegador (``ventana.py``: Edge o Chrome sin pestañas,
      o el navegador por defecto), que es otro proceso: cerrar su ventana no le
      manda nada a éste.

    Sin este watchdog ``app.on_shutdown`` nunca corre en el ``.exe``: el
    proceso queda vivo reteniendo 8080/8765 y el arranque siguiente falla con
    ``WinError 10048``.

    El período de gracia es imprescindible: un F5, una reconexión de socket o
    navegar entre páginas desconectan al cliente momentáneamente, y apagar al
    primer disconnect cerraría la app cada vez que el usuario refresca.

    Dependencias inyectadas (``contar_clientes``/``apagar``) para que la lógica
    sea testeable sin levantar NiceGUI.
    """

    def __init__(
        self,
        *,
        grace_seconds: float,
        contar_clientes: Callable[[], int],
        apagar: Callable[[], None],
    ) -> None:
        self._grace_seconds = grace_seconds
        self._contar_clientes = contar_clientes
        self._apagar = apagar
        self._cuenta_regresiva: asyncio.Task[None] | None = None

    def iniciar(self, *, plazo_primera_conexion: float) -> None:
        """Arma el plazo para la PRIMERA conexión.

        Si el usuario cierra la ventana mientras la página todavía carga —
        antes de que complete el handshake de Socket.IO— nunca hubo socket, así
        que nunca hay ``on_disconnect`` y sin esto no se programaría NADA: el
        proceso quedaría vivo para siempre con 8080/8765 tomados. El plazo es
        generoso porque cubre el arranque en frío del ``.exe``, el escaneo del
        antivirus y el lanzamiento del navegador.
        """
        self._programar(plazo_primera_conexion, "nadie llegó a conectarse")

    def cliente_conectado(self, _client: object = None) -> None:
        """Volvió alguien: cancela la cuenta regresiva en curso, si la hay."""
        self.cancelar()

    def cliente_desconectado(self, _client: object = None) -> None:
        """Arranca la cuenta regresiva si se fue el ÚLTIMO cliente.

        El chequeo del conteo no es redundante con el re-chequeo al vencer: sin
        él, con dos pestañas abiertas la cuenta arrancaría cuando se va la
        PRIMERA, y al irse la segunda ya quedaría casi agotada — el usuario
        perdería la ventana de gracia que se le promete.
        """
        if self._contar_clientes() > 0:
            return
        self._programar(self._grace_seconds, "se fue el último cliente")

    def cancelar(self) -> None:
        """Detiene la cuenta regresiva (reconexión, o apagado ya iniciado por otra vía)."""
        if self._cuenta_regresiva is not None:
            self._cuenta_regresiva.cancel()
            self._cuenta_regresiva = None

    def _programar(self, espera: float, motivo: str) -> None:
        """Programa el apagado (idempotente: no apila cuentas regresivas)."""
        if self._cuenta_regresiva is not None and not self._cuenta_regresiva.done():
            return
        self._cuenta_regresiva = asyncio.create_task(self._esperar_y_apagar(espera, motivo), name="gui-exit-watchdog")

    async def _esperar_y_apagar(self, espera: float, motivo: str) -> None:
        try:
            await asyncio.sleep(espera)
            # Re-chequeo AUTORITATIVO: el conteo al vencer es el que manda. Si
            # un cliente se reconectó sin que cliente_conectado() llegara a
            # cancelar (carrera), esto lo salva. Importa especialmente desde
            # NiceGUI 3.0, cuyo on_disconnect también corre en las reconexiones.
            if self._contar_clientes() > 0:
                logger.debug("Watchdog de cierre: hay clientes vivos al vencer el plazo, no se apaga")
                return
            logger.info(
                "Watchdog de cierre: %s tras %.1fs, apagando la app",
                motivo,
                espera,
                extra={
                    "event": "gui_watchdog_shutdown",
                    "shutdown_reason": motivo,
                    "grace_seconds": espera,
                },
            )
            self._apagar()
        except asyncio.CancelledError:
            raise
        except Exception:
            # Convención §2.5: loguear y RE-LANZAR lo desconocido. Tragarlo
            # dejaría el proceso vivo con los puertos tomados —el fallo que
            # esto viene a evitar— y sin más rastro que una línea de log; el
            # loop-exception-handler del proceso sí lo hace visible.
            logger.exception("Watchdog de cierre falló: el proceso puede quedar vivo con los puertos tomados")
            raise


async def _teardown_runtime(runtime: Mapping[str, Any]) -> None:
    """Cierra el runtime de la GUI. Cada paso corre aunque el anterior falle.

    P1-1: esto era una cadena plana. ``AuthTokenManager.revoke()`` hace un
    ``unlink`` desnudo —sin el ``suppress(OSError)`` que sí protege a su
    ``generate()``— así que un ``PermissionError`` en Windows (antivirus,
    handle abierto) se propagaba y se llevaba puestos los dos pasos que
    realmente importan: ``runner.cleanup()``, que libera el 8765, y
    ``ctx.stop()``, que suelta DB y locks. El resultado es el WinError 10048
    del post-mortem entrando por otra puerta.

    Cada fallo se loguea con stack trace: el apagado no puede abortar, pero
    tampoco puede quedar en silencio.

    Está a nivel de módulo, y no como closure de ``run_nicegui``, para que sea
    importable desde los tests — la cadena vieja no tenía forma de probarse.
    """
    auth_manager = runtime.get("auth_manager")
    runner = runtime.get("aiohttp_runner")
    ctx = runtime.get("ctx")

    pasos: list[tuple[str, Callable[[], Awaitable[None] | None]]] = []
    if auth_manager is not None:
        pasos.append(("stop_rotation", auth_manager.stop_rotation))
        pasos.append(("revoke", auth_manager.revoke))
    if runner is not None:
        pasos.append(("aiohttp runner cleanup", runner.cleanup))
    if ctx is not None:
        pasos.append(("AppContext stop", ctx.stop))
    # SIEMPRE último: la GUI y el SupervisorAgent abren dos DatabaseAgent
    # independientes sobre el MISMO ``sky_claw_state.db``, y el del supervisor
    # recién cierra cuando ``ctx.stop()`` cancela la task ``supervisor-daemon``.
    # SQLite solo borra ``-wal``/``-shm`` al cerrar la última conexión: cerrar
    # la de la GUI antes dejaba los sidecars en disco y hacía que
    # ``shutdown_all`` avisara "checkpoint incompleto" en todo apagado limpio.
    pasos.append(("cierre DatabaseAgent GUI", sky_claw_gui.close_db_agent))

    for nombre, paso in pasos:
        try:
            resultado = paso()
            if inspect.isawaitable(resultado):
                await resultado
        except Exception:
            logger.exception("Paso de apagado '%s' falló; se continúa con los siguientes", nombre)


async def _abrir_api(runner) -> None:
    """Escucha en :data:`_PUERTO_API`. Tomado por otro programa o reservado por Windows es la misma falla."""
    from aiohttp import web as aiohttp_web

    try:
        await aiohttp_web.TCPSite(runner, "127.0.0.1", _PUERTO_API).start()
    except OSError as exc:
        raise PuertoNoDisponibleError(f"no se pudo escuchar en 127.0.0.1:{_PUERTO_API}") from exc


def run_nicegui(
    args,
    *,
    port: int,
    title: str,
    show: bool = True,
    exit_on_last_client: bool = False,
) -> None:
    """Start the NiceGUI server. Bootstraps AppContext and calls ui.run().

    ``exit_on_last_client`` arma el :class:`ExitWatchdog`: al irse el último
    cliente y no volver dentro del período de gracia, se dispara
    ``app.shutdown()``. Default ``False`` a propósito — el modo web es un
    SERVIDOR y no puede morirse porque se fue el último navegador; solo el
    modo GUI (el .exe de escritorio) lo activa.

    ``show`` abre la ventana de Sky-Claw (:mod:`sky_claw.app.gui.ventana`) cuando
    el servidor ya atiende. Si el puerto está ocupado no se arma una segunda
    sesión: competiría por la base con la primera antes de morir por el puerto.
    """
    from nicegui import Client, app, ui

    if show and not ventana.puerto_libre(port):
        ventana.atender_puerto_ocupado(port)
        return

    config_path = _resolve_config_path_static(args)

    setup_app()

    _runtime: dict[str, object] = {}

    async def _bootstrap() -> None:
        if "ctx" in _runtime:
            return
        # Ítem 4 sub-3: la ruta GUI no pasa por __main__._main, así que instala
        # acá su propio loop-exception-handler (corre dentro del loop de NiceGUI)
        # para que las excepciones async no manejadas fluyan por el pipeline
        # JSON + redacción en vez del stderr por defecto de asyncio.
        install_loop_exception_handler()
        ctx = await start_full(
            args, al_completar_base=lambda: publicar_etapa(get_store(), EtapaDeArranque.HERRAMIENTAS)
        )
        _runtime["ctx"] = ctx
        set_app_context(ctx)
        publicar_etapa(get_store(), EtapaDeArranque.ASISTENTE)

        # D-01 R7: la admisión del cutover inventaría bases y snapshots (I/O que
        # puede colgarse). Se evalúa FUERA del event loop de NiceGUI y se le
        # entrega al supervisor, que así no vuelve a inventariar en el loop.
        admision_del_cutover = await run_off_loop(evaluar_admision)
        admision_del_cutover.exigir()

        # M-01.1: el supervisor comparte el DatabaseLifecycleManager del
        # AppContext para journal/locks/DLQ (shutdown coordinado + pragmas).
        supervisor = SupervisorAgent(
            admision_del_cutover=admision_del_cutover,
            # Mismo perfil MO2 que resolvió start_full para las tools del agente.
            # Sin esto el supervisor caía en su default "Default" y toda la
            # superficie de la GUI —rituales de LOOT, DynDOLOD, Pandora, Wrye Bash y
            # xEdit, vía PathResolutionService— corría sobre un perfil distinto al
            # que el agente instalaba, en el mismo proceso.
            profile_name=ctx.mo2_profile,
            hitl_guard=ctx.hitl,
            lifecycle=ctx.lifecycle.manager,
            path_validator=ctx.sandbox_validator,
            # Instalación MO2 que start_full ya seleccionó (== el mo2_root con el
            # que se armó el sandbox). Sin esto el PathResolutionService del
            # supervisor re-decidía la instalación vía MO2_PATH/auto-detección y
            # podía leer la metadata de una instancia distinta a la del sandbox
            # (split-brain instalación-seleccionada != instalación-usada).
            mo2_install_dir=ctx.mo2_install_dir,
            skyrim_install_dir=ctx.skyrim_install_dir,
            # C2: compartir el único NetworkGateway del AppContext (misma caché DNS
            # pinning + reglas de egress que el router/tools), sin duplicar política.
            gateway=ctx.network.gateway,
            # P0 (ADR 0011): la MISMA coordinación de etapa 9 que el recovery de
            # arranque, para que el ritual de la GUI y el barrido de residuo
            # miren la misma DB durable — y para que el cierre lo haga el único
            # dueño (el cleanup de AppContext), en vez de quedar una conexión
            # SQLite viva por cada supervisor construido.
            stage9_coordination=ctx.stage9_coordination,
            # P2.2 (ADR 0011): el `WorkspaceResuelto` del arranque viaja con su
            # lease de ownership vivo. `AppContext` la libera en su shutdown; el
            # supervisor sólo enhebra el snapshot para que el pipeline administrado
            # mute el root admitido con su fence.
            dyndolod_workspace=ctx.dyndolod_workspace,
            # E3-R3: la MISMA strategy que `AppContext` resolvió del config para
            # esta sesión. El supervisor la lleva al único servicio de etapa 9 que
            # comparten la GUI (dispatcher) y el agente remoto (`generate_lods`),
            # así que una sola inyección cubre las dos superficies.
            dyndolod_spawn_strategy=ctx.dyndolod_spawn_strategy,
            stage6_service=getattr(ctx, "wrye_bash_service", None),
            # PR-4a (ADR 0019): el MISMO cableado de Synthesis que `AppContext` resolvió del
            # config (backend, broker, `instance_id`, Fase 1). `standalone` por defecto.
            synthesis_cableado=ctx.synthesis_cableado,
            # PR 4b2a (D-L): el MISMO cableado de BodySlide que usa el agente (ejecutable, destino MO2 y
            # presets guardados). La GUI no los resuelve por su cuenta.
            bodyslide_cableado=ctx.bodyslide_cableado,
            # T-27: el MISMO lanzador de Pandora que usa el agente (dentro de MO2, la guardia o ninguno).
            pandora_lanzador=ctx.pandora_lanzador,
            grass_vfs_broker=ctx.vfs_broker,
            # Servicio ÚNICO de LOOT: la MISMA instancia que usa el agente LLM
            # (`run_loot_sort`), construida una vez por `AppContext` con el runner VFS
            # y `require_vfs=True` (nunca degrada a un subprocess LOOT standalone).
            # No se pasa `loot_runner`: con el servicio inyectado la composition lo
            # rechaza. Ancla: tests/test_loot_servicio_unico.py.
            loot_service=ctx.loot_service,
            # Falla cerrado si algún día start_full no publica el servicio: el
            # respaldo de la composition exige VFS en vez de degradar a un LOOT
            # standalone. Con el servicio presente vale False y no aplica.
            require_vfs=ctx.loot_service is None,
            # Fase 1 AI-assisted: callable lazy que resuelve router/sesión del
            # AppContext EN CADA llamada (el router se monta en start_full,
            # después de construir el supervisor; el hot-swap de provider se ve
            # sin recablear). Stack lock-only → el advisor degrada a manual_only.
            patch_advisor_llm=ctx.make_patch_advisor_llm(),
        )
        _runtime["supervisor"] = supervisor

        async def _publicar_etapa9_cuando_el_supervisor_este_listo() -> None:
            # #661: la tool remota `generate_lods` (Telegram / `/api/chat`) delega
            # en ESTE servicio de etapa 9 —el del composition root del supervisor—,
            # no en uno propio: mismo lock, coordinación y workspace que el ritual
            # de la GUI. Se publica recién con el supervisor listo (review Codex,
            # PR #740): Telegram ya escucha durante el arranque, y antes de
            # `supervisor.start()` el lock manager y el journal no existen.
            await supervisor.esperar_listo()
            ctx.publicar_servicio_de_etapa9(supervisor.dyndolod_service)
            # PR-4b1 (ADR 0019 §2.6): `run_synthesis` del agente corre la MISMA strategy del
            # dispatcher de este supervisor (sandbox + HITL post-run, raíz administrada, HOLD).
            ctx.publicar_entrada_de_synthesis(supervisor)
            ctx.publicar_entrada_de_grass(supervisor)

        # Phase 1: bridge the supervisor's telemetry onto the GUI store so the
        # Vitalidad bars + header HUD render real CPU/RAM/GPU. subscribe() only
        # appends to the bus' subscription list, so it is safe to register before
        # supervisor.start() boots the bus.
        store = get_store()
        supervisor.event_bus.subscribe("system.telemetry.*", _make_telemetry_store_bridge(store))

        # Fase 2: route destructive-tool (Ritual) approvals to the GUI so the
        # "Modo local" toggle / Aprobar-Denegar modal can satisfy the HITL gate.
        _install_gui_hitl_bridge(ctx, store)

        ctx._track_task(supervisor.start(), name="supervisor-daemon")
        ctx._track_task(_publicar_etapa9_cuando_el_supervisor_este_listo(), name="publicar-etapa9")
        ctx._track_task(_gui_logic_loop(ctx), name="gui-logic-loop")
        ctx._track_task(_gui_mod_update_loop(ctx), name="gui-mod-update")

        # Phase 1: one-shot environment scan → Ritual availability (LOOT/SSEEdit/…).
        # Seeded from the user's configured paths so manual setups report tools as
        # installed (follow-up #2 / #209) rather than relying on auto-detection.
        await _publicar_lector_wb315(ctx, store)
        ctx._track_task(_run_environment_scan(_build_environment_scanner(ctx), store), name="gui-env-scan")

        # aiohttp sub-server for /api/chat + /ws/ui (GUI↔daemon chat).
        # Runs on _PUERTO_API so external scripts and AgentCommunicationClient
        # can reach the chat endpoint without conflicting with NiceGUI.
        from aiohttp import web as aiohttp_web

        from sky_claw.app.security.auth_token_manager import AuthTokenManager
        from sky_claw.app.web.app import WebApp

        auth_manager = AuthTokenManager()
        await asyncio.to_thread(auth_manager.generate)
        await auth_manager.start_rotation()
        _runtime["auth_manager"] = auth_manager

        session = ctx.session
        if session is None:
            raise RuntimeError("El arranque terminó sin sesión HTTP: no se puede abrir la API local del chat.")
        web_app_inst = WebApp(router=ctx.router, session=session, auth_manager=auth_manager)
        aiohttp_app = web_app_inst.create_app()
        runner = aiohttp_web.AppRunner(aiohttp_app)
        await runner.setup()
        await _abrir_api(runner)
        _runtime["aiohttp_runner"] = runner
        logger.info("aiohttp API server started on 127.0.0.1:%d (/api/chat)", _PUERTO_API)

        set_runtime_context(app_context=ctx, config_path=config_path, supervisor=supervisor)
        logger.info("Sky-Claw Daemon Core initialised; runtime context published.")

    async def _arrancar() -> None:
        try:
            await _bootstrap()
        except Exception as exc:
            # NiceGUI registra la excepción y sigue sirviendo la página, que quedaría esperando para siempre.
            publicar_falla(get_store(), exc, config=config_path, registros=default_log_dir())
            raise

    app.on_startup(_arrancar)

    if exit_on_last_client:
        watchdog = ExitWatchdog(
            grace_seconds=_EXIT_WATCHDOG_GRACE_SECONDS,
            contar_clientes=lambda: contar_clientes_con_socket_vivo(Client.instances),
            apagar=app.shutdown,
        )
        _runtime["exit_watchdog"] = watchdog
        app.on_connect(watchdog.cliente_conectado)
        app.on_disconnect(watchdog.cliente_desconectado)

        async def _armar_plazo_primera_conexion() -> None:
            # Dentro de on_startup: necesita el loop corriendo para crear la task.
            watchdog.iniciar(plazo_primera_conexion=_EXIT_WATCHDOG_FIRST_CONNECT_SECONDS)

        app.on_startup(_armar_plazo_primera_conexion)
        logger.info(
            "Watchdog de cierre armado: %.0fs tras irse el último cliente, %.0fs si nadie se conecta",
            _EXIT_WATCHDOG_GRACE_SECONDS,
            _EXIT_WATCHDOG_FIRST_CONNECT_SECONDS,
        )

    async def _shutdown() -> None:
        # Frena la cuenta regresiva antes del teardown: si el apagado lo
        # disparó otra vía, una task del watchdog viva sería una task de fondo
        # más que drenar (y llamaría app.shutdown() sobre un server que ya está
        # cerrando).
        reloj = _runtime.get("exit_watchdog")
        if isinstance(reloj, ExitWatchdog):
            reloj.cancelar()
        await _teardown_runtime(_runtime)

    app.on_shutdown(_shutdown)

    if show:
        from nicegui.server import Server

        async def _abrir_ventana() -> None:
            await ventana.abrir_al_arrancar(
                port,
                servidor_listo=lambda: Server.instance.started,
                # Pedir la página ya crea un cliente: no hace falta esperar al socket.
                alguien_llego=lambda: bool(Client.instances),
                espera=_VENTANA_CONEXION_SECONDS,
            )

        app.on_startup(_abrir_ventana)

        def _cerrarse_con_sky_claw(cliente: Client) -> None:
            cliente.run_javascript(ventana.JS_CERRARSE_CON_SKY_CLAW)

        app.on_connect(_cerrarse_con_sky_claw)

    # ``show=False``: la ventana la abre ``ventana.py``, no NiceGUI.
    ui.run(
        title=title,
        favicon=sky_claw_gui.RUTA_ICONO,
        dark=True,
        language=idioma.iniciar(config_path, get_store()),
        show=False,
        reload=False,
        port=port,
        host="127.0.0.1",
    )
