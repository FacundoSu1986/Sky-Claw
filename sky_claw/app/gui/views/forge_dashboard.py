"""Forge Panel — faithful port of the HiFi "Panel del Draconato" mockup.

Ports the standalone design (Sky-Claw Forge.dc.html) to the live NiceGUI shell.
Las piezas de la sección «Panel» toman su aspecto de styles.css (§16 metal, emblemas y
pergamino; §18 cada tarjeta): acá van el dato, el tono y las animaciones, que viajan inline
junto a su clase marcadora. Las otras pantallas conservan los estilos inline del mockup.
Decorative chrome is emitted via ``ui.html``; interactive controls (nav, Preparar
Juego, Ver Todo, chat) are real elements wired to the existing callbacks.

Keyframes used by the inline styles (scAurora/scEmber/scPulse/scShimmer/scBlink)
live in styles.css §14. Entry point :func:`render_forge_dashboard` keeps the same
signature as the old ``render_dashboard`` so the wiring in ``sky_claw_gui`` is
untouched.
"""

from __future__ import annotations

import contextlib
import html as _html
from collections.abc import Awaitable, Callable
from typing import Any

from nicegui import app, ui

from sky_claw.app.gui.controllers.apariencia import (
    CLARO,
    CLAVE_MODO_ENTERPRISE,
    CLAVE_TEMA,
    ENTERPRISE,
    HIELO,
    MODOS_ENTERPRISE,
    OSCURO,
    TEMAS,
    modo_enterprise_vigente,
    tema_vigente,
)
from sky_claw.app.gui.controllers.bodyslide_traba_controller import (
    TEXTO_DEL_BOTON,
    hay_avisos_de_bodyslide,
    traba_de_bodyslide,
)
from sky_claw.app.gui.controllers.etapa9_estado import (
    STORE_KEY_CHECKLIST_ETAPA9,
    lineas_de_progreso,
    texto_de_cuarentena,
)
from sky_claw.app.gui.controllers.loot_resultado import clear_loot_result_owned, resolve_loot_resultado
from sky_claw.app.gui.controllers.ritual_runner import (
    CLIENT_KEY_AUTO_APPROVE,
    CLIENT_KEY_MODO_DE_INTERACCION,
    FASE_EJECUTANDO,
    FASE_INSTALANDO,
    MODOS_DE_INTERACCION,
    RITUAL_INSTALLER_MAP,
    RITUAL_TOOL_MAP,
    RITUALES_CON_MODO_DE_INTERACCION,
    STORE_KEY_RITUAL_FEEDBACK,
    STORE_KEY_RITUAL_PREFLIGHT,
    diagnostico_crash_de,
    diagnostico_parallax_de,
    eleccion_bodyslide_de,
    limpiar_diagnostico_crash,
    limpiar_diagnostico_parallax,
    limpiar_eleccion_bodyslide,
    lineas_del_diagnostico_parallax,
    modo_de_interaccion_o_defecto,
    resolve_ritual_resume_action,
    resolve_visible_pending_hitl,
    ritual_en_curso,
    vista_de_eleccion_bodyslide,
)
from sky_claw.app.gui.gui_helpers import _FRAGMENTO, aplicar_tema
from sky_claw.app.gui.icons import (
    _ICON_LOCK,
    _ICON_SHIELD_CHECK,
    _ICON_SWORDS,
    _ICON_UNLOCK,
    _icon_emblema,
)
from sky_claw.app.gui.idioma import CLAVE_IDIOMA, IDIOMAS
from sky_claw.app.gui.idioma import texto as traducir
from sky_claw.app.gui.ornaments import divisor_linea_html, emblema_html, filo_de_boton, medallon_html
from sky_claw.app.gui.state import get_store
from sky_claw.avisos_legales import URL_CODIGO, leer_documento
from sky_claw.local.mo2.vfs_quarantine import QUE_PUDO_QUEDAR_VIVO

from . import enterprise
from .grass_panel import crear_panel_grass
from .sections import create_preflight_panel
from .sections.acerca_de import crear_tarjeta_acerca_de
from .sections.asistente_wb315 import entrada_asistente_wb315
from .sections.cofre import crear_tarjeta_cofre
from .sections.copia_wb import boton_copia_wb
from .sections.crash_juego import crear_informe_de_crash
from .sections.guia_etapa9 import crear_guia_antes_de_arrancar, html_del_paso, vista_de_checklist
from .sections.voz import BORRADOR, controles_de_voz

# Stash for the HITL respond callback so the module-level modal refreshable can
# reach it (set per render in render_forge_dashboard, like the live panels read
# the global store). Keyed to keep the indirection explicit.
_HITL_CALLBACKS: dict[str, Callable] = {}

# F-001 (post-D2): el MISMO patrón de stash para la acción de Resume del panel
# de feedback — el botón "Continuar DynDOLOD" no llama al service directamente:
# invoca el callback que el page cablea a ``run_ritual_resume`` (mismo
# dispatcher, mismo HITL, mismo single-flight).
_RITUAL_RESUME_CALLBACKS: dict[str, Callable] = {}

# P-3c-2: la lectura del estado de la etapa 9 (progreso + cuarentena). La cablea el page (sky_claw_gui) a
# ``leer_estado_de_la_etapa9``; el panel la consulta en cada refresco del timer vivo y no decide nada por su cuenta.
_ETAPA9_CALLBACKS: dict[str, Callable] = {}

# BodySlide PR 4b2b: abrir la elección, elegir grupo y confirmar el preset. Los cablea el page (sky_claw_gui) a los
# lanzadores de ``ritual_runner``; el panel solo expresa la intención del operador. «restaurar» y «descartar_avisos»
# van a ``bodyslide_traba_controller``.
_BODYSLIDE_CALLBACKS: dict[str, Callable] = {}

# P11 (rig MVP 2026-12-07): «Habilitar orden de carga» del panel de resultado de LOOT. Lo cablea el page (sky_claw_gui)
# al controlador del cutover; el panel sólo junta la evidencia del operador en el modal de confirmación.
_CUTOVER_CALLBACKS: dict[str, Callable] = {}


def _dialogo_fuera_de_paneles(titulo: str) -> ui.dialog:
    """Modal creado en el layout del cliente, fuera de todo ``@ui.refreshable`` (rig MVP 10/12, P22).

    Un ``ui.dialog()`` nace dentro del contenedor del contexto actual. Abierto desde un panel que el timer refresca
    cada 2,5 s (``_etapa9_estado_panel``), el refresco lo borraba y el modal se cerraba antes de poder escribir. En el
    layout del cliente ningún refresco lo alcanza; al cerrarse se borra para no acumular modales.
    ``titulo`` es el nombre que anuncia un lector de pantalla: el encabezado visible no nombra al diálogo.
    Ancla: ``tests/test_dialogos_fuera_de_paneles.py`` (todo modal de la GUI nace acá).
    """
    with ui.context.client.layout:
        dialog = ui.dialog()
    dialog.props["aria-label"] = titulo
    # Quasar lleva el modal a <body>: no hereda la clase del contenedor.
    aplicar_tema(dialog, get_store())
    dialog.on("hide", lambda _=None: dialog.delete())
    return dialog


#: Tarjeta de TODO modal del shell (las confirmaciones de ``_dialogo_fuera_de_paneles`` y el overlay
#: HITL): la placa biselada de la Forja (styles.css §16) pone fondo, filo, marco interior y sombra. El
#: inline de cada modal sólo dimensiona. Ancla: ``tests/test_gui_ornamentos.py`` (censo por AST).
_TARJETA_MODAL = "sc-placa sc-placa--modal"


# P20 (rig MVP 2026-12-10): el chat se repinta en su propio @ui.refreshable. Antes, cada mensaje
# reconstruía la página entera (``is_loading`` → ``main_page.refresh``) y el scroll volvía arriba.
# El page (sky_claw_gui) cablea ``leer`` para que cada refresco lea los mensajes FRESCOS: un
# refreshable re-ejecuta con los argumentos de su último render, que acá estarían viejos.
_CHAT_FUENTE: dict[str, Callable[[], tuple[list[dict[str, Any]], bool]]] = {}

# Guard en app.storage.client (P1-7): render_forge_dashboard puede re-ejecutarse
# muchas veces en la vida de una pestaña — main_page es @ui.refreshable y hay
# ~10 claves del store suscriptas a su refresh (active_section, mods_list, etc).
# Sin este guard, cada re-render apilaba otro handler de on_connect que nunca se
# libera, y una reconexión terminaba disparando _hitl_modal_panel.refresh una
# vez por cada render que hubo en vez de una sola (review de PR #373).
_HITL_RECONNECT_HOOK_KEY = "hitl_reconnect_hook_armado"

ACCENT = "#c8a86a"
ACCENT_BRIGHT = "#ecd9a8"
GLOW = "rgba(200,168,106,.45)"
RED = "#d8584e"
RED_SOFT = "#e88a82"
FROST = "#86b9d4"
GREEN = "#5f9c6b"

# ── Reactive-store keys for live system data (written by the bootloader) ────────
# Telemetry percentages (0-100) sampled by TelemetryDaemon → CoreEventBus →
# the GUI store. ``sys_gpu`` is ``None`` when no NVIDIA GPU/pynvml is present.
STORE_KEY_CPU = "sys_cpu"
STORE_KEY_GPU = "sys_gpu"
STORE_KEY_RAM = "sys_ram"
# EnvironmentSnapshot produced by EnvironmentScanner.scan() at startup.
STORE_KEY_ENV = "environment_snapshot"
STORE_KEY_LECTOR_WB315 = "lector_wb315_verificado"
# Preferencia persistida «Modo local por defecto» (Ajustes → ``config.toml``).
# La publica ``sky_claw_gui.cargar_modo_local_defecto`` y su ÚNICO lector de
# decisión es ``modo_local_enabled`` (ancla AST en test_modo_local_persistente.py).
CONFIG_KEY_MODO_LOCAL_DEFECTO = "gui_auto_approve_rituals"
STORE_KEY_MODO_LOCAL_DEFECTO = "modo_local_defecto"
# Preferencia APARTE para las descargas de red (egress): «Modo local»/F8 no la
# enciende. Único lector de decisión: ``descargas_auto_enabled``.
CONFIG_KEY_DESCARGAS_AUTO = "gui_auto_approve_downloads"
STORE_KEY_DESCARGAS_AUTO = "descargas_auto_defecto"
#: Clave de ``config.toml`` → clave del store, de TODAS las preferencias de
#: aprobación. Congelada por igualdad literal en test_modo_local_persistente.py:
#: persistencia, carga y validación iteran esta tabla, así que una preferencia
#: nueva no puede quedar a medio cablear.
PREFERENCIAS_DE_APROBACION: dict[str, str] = {
    CONFIG_KEY_MODO_LOCAL_DEFECTO: STORE_KEY_MODO_LOCAL_DEFECTO,
    CONFIG_KEY_DESCARGAS_AUTO: STORE_KEY_DESCARGAS_AUTO,
}

# Heartbeat (seconds) for the component-level live refresh of the Vitalidad bars
# and the header HUD. A ``ui.timer`` re-renders ONLY those two containers at this
# cadence so CPU/GPU/RAM visibly pulse without a full page refresh (which would
# reset the chat input). Telemetry itself is sampled at ~1 Hz upstream; 2.5s keeps
# the bars lively while staying cheap (Codex review #3 on #209).
LIVE_REFRESH_SECONDS = 2.5

# ── Navigation (label, section key, lucide path, tone) ─────────────────────────
_NAV: list[dict[str, str]] = [
    {"key": "Dashboard", "d": "M3 9.5 12 3l9 6.5V20a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1z"},
    {
        "key": "Mods",
        "d": "M21 16V8a2 2 0 0 0-1-1.7l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.7l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z",
    },
    {
        "key": "Conflicts",
        "d": "M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0zM12 9v4M12 17h.01",
    },
    {"key": "Downloads", "d": "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"},
    {
        "key": "Settings",
        "d": "M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6",
    },
]

# ── Rituales de la Forja (label · desc · técnico · tono) ────────────────────────
#: ``tool`` maps each ritual to its EnvironmentScanner key (scanner.py tool_defs)
#: so availability is derived from a real disk scan, not hardcoded. También es la
#: clave de su emblema en ``ornaments.EMBLEMAS``.
_RITUALS: list[dict[str, str]] = [
    {
        "label": "Ordenar Mods",
        "desc": "Organiza el orden de carga para evitar conflictos.",
        "tech": "LOOT",
        "tool": "loot",
        "tone": ACCENT,
    },
    {
        "label": "Limpiar Archivos",
        "desc": "Elimina registros sucios de los plugins oficiales.",
        "tech": "SSEEdit",
        "tool": "xedit",
        "tone": ACCENT,
    },
    {
        "label": "Crear Parche",
        "desc": "Genera un parche de compatibilidad entre tus mods.",
        "tech": "Wrye Bash",
        "tool": "wrye_bash",
        "tone": ACCENT,
    },
    {
        "label": "Generar Animaciones",
        "desc": "Actualiza los grafos de comportamiento del juego.",
        "tech": "Pandora",
        "tool": "pandora",
        "tone": "#b98d47",
    },
    {
        "label": "Optimizar Gráficos",
        "desc": "Genera LODs para el rendimiento visual a distancia.",
        "tech": "DynDOLOD",
        "tool": "dyndolod",
        "tone": ACCENT,
    },
    # BodySlide PR 4b2b: su botón no corre el payload genérico del ritual (sin grupo ni preset). Abre la vista de
    # elección: el operador elige el grupo y confirma un preset verificado; la corrida lleva los dos explícitos.
    {
        "label": "Forjar Cuerpos",
        "desc": "Construye las mallas de cuerpos y ropa con el preset que elijas.",
        "tech": "BodySlide",
        "tool": "bodyslide",
        "tone": "#c78a66",
    },
    # SKSE no es un ritual que se "ejecute" como los otros cinco: es el runtime que
    # el juego carga. Vive igual en esta grilla porque es la ÚNICA superficie donde
    # el operador puede aprobar su instalación (`RITUAL_INSTALLER_MAP["skse"]`), y sin
    # tarjeta ese instalador es código muerto — nadie puede apretarlo. Que no tenga
    # entrada en `RITUAL_TOOL_MAP` es lo que hace que `_ritual_action` no le prometa
    # un botón "Ejecutar" cuando ya está instalado.
    {
        "label": "Extender el Motor",
        "desc": "Instala SKSE, requerido por la mayoría de los mods con scripts.",
        "tech": "SKSE",
        "tool": "skse",
        "tone": "#b98d47",
    },
    # Community Shaders comparte la naturaleza de SKSE en la grilla: es un
    # instalador aprobado desde la GUI (`RITUAL_INSTALLER_MAP["community_shaders"]`)
    # y sin tarjeta ese instalador es código muerto. La detección es por
    # sentinel del mod bajo mo2_root/mods (caso especial del scanner): el VFS
    # de MO2 no es visible. Tampoco tiene entrada en `RITUAL_TOOL_MAP`: nada
    # de "Ejecutar" cuando ya está instalado.
    {
        "label": "Renderizado Moderno",
        "desc": "Instala Community Shaders y sus dependencias (SKSE + sin ENB + preloader de Engine Fixes).",
        "tech": "Community Shaders",
        "tool": "community_shaders",
        "tone": "#7fb38b",
    },
]

#: Rituales cuyo botón abre una elección antes de correr (BodySlide: grupo y preset). Nunca reciben ``on_ritual_run``.
RITUALES_CON_ELECCION = frozenset({"bodyslide"})

#: Tarjetas de cifras del Panel. ``emblema`` es su dibujo en ``ornaments.EMBLEMAS`` y la clave de su
#: valor en :func:`_stats`.
_KPIS: tuple[dict[str, str], ...] = (
    {
        "emblema": "mods",
        "tone": ACCENT,
        "label": "MODS ACTIVOS",
        "titulo": "Mods activos",
        "unit": "",
        "sub": "guardando Tamriel",
    },
    {
        "emblema": "pending",
        "tone": ACCENT,
        "label": "PENDIENTES",
        "titulo": "Actualizaciones",
        "unit": "",
        "sub": "esperan renovación",
    },
    {
        "emblema": "conflicts",
        "tone": RED,
        "label": "CONFLICTOS",
        "titulo": "Conflictos",
        "unit": "",
        "sub": "requieren tu juicio",
    },
    {
        "emblema": "space",
        "tone": FROST,
        "label": "ESPACIO",
        "titulo": "Espacio en uso",
        "unit": "GB",
        "sub": "en mods activos",
    },
)


def _e(s: Any) -> str:
    return _html.escape(str(s))


def _es_enterprise() -> bool:
    return tema_vigente(get_store().get(CLAVE_TEMA)) == ENTERPRISE


class _BloqueConTema(ui.element):
    """La suscripción vive lo que vive el bloque, incluso si se navega durante el guardado."""

    _desvincular: Callable[[], None] | None = None

    def al_cambiar(self, clave: str, actualizar: Callable[[], None]) -> None:
        actualizar()
        self._desvincular = get_store().subscribe(clave, actualizar)

    def _handle_delete(self) -> None:
        if self._desvincular:
            self._desvincular()
        super()._handle_delete()


def _cb(callbacks: dict[str, Callable], name: str) -> Callable | None:
    fn = callbacks.get(name)
    return fn if callable(fn) else None


def _fmt_pct(value: float | None) -> str:
    """Format a 0-100 metric as ``"NN%"``, or ``"N/D"`` when unknown (None)."""
    if value is None:
        return traducir("nav.nd")
    return f"{int(round(value))}%"


def _initials(name: str) -> str:
    """Deriva hasta 2 letras de iniciales del nombre visible (A3).

    Con una sola palabra toma sus dos primeras letras; con varias, la inicial de
    las dos primeras. Cae a ``"?"`` cuando no hay nombre — así el avatar deja de
    ser el literal "DS" hardcodeado y pasa a derivarse del estado.
    """
    words = str(name or "").split()
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[1][0]).upper()


def _identity_html(name: str, role: str) -> str:
    """Construye el bloque de identidad del header (A3), data-driven.

    Seam puro (sin ``ui.*``): reemplaza los literales "Dovahkiin" / "Maestro de
    la Forja" / "DS" por ``name`` / ``role`` y las iniciales calculadas. Escapa
    todo el contenido para no inyectar HTML.
    """
    return (
        '<div class="sc-identity">'
        '<div class="sc-identity-text" style="text-align:right; white-space:nowrap;">'
        f"<div style=\"font-family:'Cinzel',serif; font-size:13px; color:#e6dcc4; letter-spacing:.04em;\">{_e(name)}</div>"
        f"<div style=\"font-family:'EB Garamond',serif; font-style:italic; font-size:11.5px; color:#a69d88;\">{_e(role)}</div></div>"
        "<div style=\"width:42px; height:42px; border-radius:50%; display:flex; align-items:center; justify-content:center; font-family:'Cinzel',serif; font-weight:700; font-size:15px; color:#1a120c; background:radial-gradient(circle at 38% 32%, #f0d79a, #c8a86a 62%, #8a6c38); border:1.5px solid #f0d79a; box-shadow:0 0 16px rgba(200,168,106,.45);\">"
        f"{_e(_initials(name))}</div></div>"
    )


def _vital_bar_width(value: float | None) -> int:
    """Clamp a metric to a 0-100 bar width; unknown metrics render empty."""
    if value is None:
        return 0
    return max(0, min(100, int(round(value))))


def _ritual_status(snapshot: Any, tool_key: str, *, lectura: bool | None = None) -> str:
    """Derive a ritual's tool state from the environment snapshot.

    Devuelve ``"available"`` / ``"missing"`` / ``"present_unverified"`` cuando
    corrió un escaneo, o ``"unknown"`` antes de que el primer snapshot de
    :class:`EnvironmentScanner` aterrice en la store — así la UI nunca afirma que
    una herramienta está instalada sin prueba.

    ``"present_unverified"`` hoy solo lo puede producir SKSE: con la versión exacta
    de Skyrim ilegible, el scanner degrada su detección a "loader + algún DLL de
    runtime" (presencia) y nadie probó el build. Colapsarlo en ``available`` le
    mostraría al operador un cartel de compatibilidad que #491 rechazó.
    """
    if tool_key == "wrye_bash" and lectura is not None:
        # El ejecutable clásico no sustituye un auxiliar no verificado y viceversa.
        return "available" if lectura is True else "missing"
    if snapshot is None:
        return "unknown"
    has_tool = getattr(snapshot, "has_tool", None)
    if not callable(has_tool):
        return "unknown"
    if not has_tool(tool_key):
        return "missing"
    if tool_key == "skse" and _skse_present_but_unverified(snapshot):
        return "present_unverified"
    return "available"


def _skse_present_but_unverified(snapshot: Any) -> bool:
    """Lee la señal que calcula :class:`EnvironmentSnapshot` (evidencia ya escaneada).

    ``getattr`` defensivo: la store puede traer objetos que no son snapshots reales
    antes del primer scan, y ahí la señal no existe — sin evidencia no se degrada.
    """
    probe = getattr(snapshot, "skse_present_but_unverified", None)
    if not callable(probe):
        return False
    return bool(probe())


def _ritual_action(tool_key: str, state: str) -> str:
    """Qué ofrece el botón de una tarjeta: ``run``, ``install``, ``installed`` o ``none``.

    Se deriva de los dos mapas de cableado en vez de un flag por tarjeta, para que una
    tarjeta nunca prometa un botón que no tiene a dónde ir:

    * ``run`` exige estar en ``RITUAL_TOOL_MAP`` (el dispatcher que lo ejecuta).
    * ``install`` exige estar en ``RITUAL_INSTALLER_MAP`` (el método de ``ToolsInstaller``).
    * ``installed`` es un tool presente que Sky-Claw no ejecuta: no hay acción, pero
      tampoco es "falta algo".
    * ``none`` es el resto: sin scan todavía, o faltante sin auto-instalador.

    SKSE es el caso que motiva las dos ramas del medio: tiene instalador y **no** tiene
    —ni puede tener— dispatcher, porque es un runtime que carga el juego, no una tool
    que Sky-Claw ejecute. Con el estado genérico, una tarjeta ``available`` cableaba el
    botón a ``on_ritual_run`` y prometía "Ejecutar" sobre un dispatcher inexistente.

    ``installed`` y ``none`` están separados a propósito, aunque ninguno dispare una
    acción: colapsarlos mandaba el botón "Instalado" a la rama del aviso interino de
    :func:`_ritual_card`, que notifica "disponible en la próxima iteración" — sobre un
    componente que ya está instalado (revisión adversarial de #429).
    """
    if state == "available":
        if tool_key in RITUALES_CON_ELECCION:
            # BodySlide PR 4b2b: «run» despacharía el payload genérico, sin grupo ni preset.
            return "elegir"
        return "run" if tool_key in RITUAL_TOOL_MAP else "installed"
    if state == "present_unverified":
        # Presencia sin compatibilidad probada: la única acción honesta es el seam
        # de verificación (`ensure_skse`), que en el caso idempotente devuelve
        # PRESENT_BUT_UNVERIFIED sin HITL, sin egress y sin writes — y el runner lo
        # publica como `warning`, no como éxito verde.
        return "verify" if tool_key in RITUAL_INSTALLER_MAP else "none"
    if state == "missing" and tool_key in RITUAL_INSTALLER_MAP:
        return "install"
    return "none"


def _derive_status(m: dict[str, Any]) -> str:
    """Map a mod row to a display status.

    Live registry rows (from ``ctx.registry.search_mods``) carry
    ``installed``/``enabled_in_vfs`` rather than ``status``, so defaulting to
    "active" would paint disabled/uninstalled mods as enabled (Codex review on
    #208). Honour an explicit ``status`` first, then the registry flags, and fall
    back to the safe "inactive".
    """
    raw = m.get("status")
    if raw:
        return str(raw)
    if "enabled_in_vfs" in m or "installed" in m:
        return "active" if m.get("enabled_in_vfs") else "inactive"
    return "inactive"


# ═══════════════════════════════════════════════════════════════════════════════
def render_forge_dashboard(
    stats: dict[str, Any],
    mods: list[dict[str, Any]],
    chat_messages: list[dict[str, Any]],
    is_thinking: bool,
    callbacks: dict[str, Callable],
    active_section: str = "Dashboard",
    identity: dict[str, str] | None = None,
    search_query: str = "",
    conflicts_list: list[dict[str, Any]] | None = None,
    settings: dict[str, Any] | None = None,
    downloads: dict[str, Any] | None = None,
    resolved_conflicts: list[dict[str, Any]] | None = None,
    perfil_mo2: str | None = None,
) -> None:
    """Render the full Forge shell (sidebar + header + scroll content).

    ``identity`` alimenta el bloque de usuario del header (A3) y ``search_query``
    pre-filtra la pantalla de Mods cuando el usuario busca desde el header (A1).
    """
    active = int(_safe(stats, "active_mods"))
    pending = int(_safe(stats, "pending_updates"))
    conflicts = int(_safe(stats, "conflicts_count"))
    storage = _safe(stats, "storage_used")
    connected = bool(get_store().get("is_agent_connected"))

    if active_section not in ("Dashboard", "Panel"):
        ui.run_javascript("window.skyClawVoz?.cancelar()")

    # Shell de aplicación a pantalla completa: alto fijo al viewport y el scroll
    # vive DENTRO del contenido (.sc-scroll). Con ``min-height`` la página entera
    # scrolleaba y el sidebar se estiraba con el contenido, así que la Vitalidad
    # del Sistema quedaba ~1000px debajo del pliegue en el Panel.
    root = (
        "--sky-accent:#c8a86a; position:relative; display:flex; height:100vh; width:100%; overflow:hidden;"
        "font-family:'EB Garamond',Georgia,serif; color:#e8e2d4;"
        "background:radial-gradient(130% 62% at 50% -12%, rgba(64,156,131,.18), transparent 56%),"
        "linear-gradient(180deg, rgba(8,11,15,.91), rgba(7,9,12,.975)),"
        "repeating-linear-gradient(135deg, rgba(255,255,255,.018) 0px, rgba(255,255,255,.018) 2px, transparent 2px, transparent 14px),"
        "repeating-linear-gradient(45deg, rgba(200,168,106,.014) 0px, rgba(200,168,106,.014) 1px, transparent 1px, transparent 22px),"
        "radial-gradient(circle at 20% 30%, #1a212b 0%, #0d1117 48%, #07090c 100%);"
        "background-attachment:fixed; -webkit-font-smoothing:antialiased;"
    )
    # Fase 2: expose the HITL respond callback to the module-level modal panel.
    _HITL_CALLBACKS["respond"] = _cb(callbacks, "on_hitl_respond")
    # F-001 (post-D2): expone la acción de Resume al panel de feedback. El
    # callback lo cablea el page (sky_claw_gui) a run_ritual_resume — la GUI
    # expresa intención y nada más.
    _RITUAL_RESUME_CALLBACKS["resume"] = _cb(callbacks, "on_ritual_resume")
    _ETAPA9_CALLBACKS["estado"] = _cb(callbacks, "on_etapa9_estado")
    # #997: «Revisar de nuevo» de la guía de la etapa 9 (el checklist lo arma el servicio, en segundo plano).
    _ETAPA9_CALLBACKS["revisar"] = _cb(callbacks, "on_etapa9_revisar")
    # Rig MVP 2026-12-07 (P12): «Liberar cuarentena» del lock huérfano, con la evidencia del operador.
    _ETAPA9_CALLBACKS["liberar"] = _cb(callbacks, "on_cuarentena_liberar")
    _BODYSLIDE_CALLBACKS["abrir"] = _cb(callbacks, "on_bodyslide_abrir")
    _BODYSLIDE_CALLBACKS["grupo"] = _cb(callbacks, "on_bodyslide_grupo")
    _BODYSLIDE_CALLBACKS["confirmar"] = _cb(callbacks, "on_bodyslide_confirmar")
    _BODYSLIDE_CALLBACKS["ganador"] = _cb(callbacks, "on_bodyslide_ganador")
    _BODYSLIDE_CALLBACKS["restaurar"] = _cb(callbacks, "on_bodyslide_restaurar")
    _BODYSLIDE_CALLBACKS["descartar_avisos"] = _cb(callbacks, "on_bodyslide_descartar_avisos")
    _CUTOVER_CALLBACKS["habilitar"] = _cb(callbacks, "on_cutover_habilitar")
    _CUTOVER_CALLBACKS["recuperar"] = _cb(callbacks, "on_reserva_recuperar")
    _CUTOVER_CALLBACKS["leer_reserva"] = _cb(callbacks, "on_reserva_leer")
    _CHAT_FUENTE["leer"] = _cb(callbacks, "leer_chat") or (lambda: (chat_messages, is_thinking))
    with ui.element("div").classes("sc-shell").style(root) as shell:
        shell.props["data-seccion"] = active_section
        ui.html("<i></i><i></i><i></i><i></i>").classes("sc-marco").props('aria-hidden="true"')
        # Live heartbeat for the vitals bars + header HUD. Refresh ONLY those two
        # @ui.refreshable containers (never the whole page), so CPU/GPU/RAM pulse
        # while the chat input keeps its text. Created inside the page slot so it is
        # torn down on navigation / full refresh — timers never pile up (Codex #3).
        # P-3c-2: el mismo latido refresca el panel de progreso/cuarentena de la etapa 9 (lectura en memoria, barata).
        ui.timer(
            LIVE_REFRESH_SECONDS,
            lambda: (_vitals_panel.refresh(), _hud_panel.refresh(), _etapa9_estado_panel.refresh()),
        )
        # Keyboard shortcut (F8) to flip "Modo local" without reaching for the mouse.
        ui.keyboard(on_key=_on_modo_local_key)
        ui.html(
            '<div class="sc-vineta" style="position:absolute; inset:0; pointer-events:none; z-index:0;'
            " box-shadow:inset 0 0 220px 50px rgba(0,0,0,.72);"
            ' background:radial-gradient(135% 95% at 50% -5%, transparent 58%, rgba(0,0,0,.4));"></div>'
        )
        # Overlays driven by the store (own refreshables → never reset the chat).
        _hitl_modal_panel()
        # Tras un F5 con una aprobación pendiente, el primer render corre ANTES
        # del handshake, así que todavía no hay tab_id y el modal no se dibuja.
        # Nada más lo despertaría: el store no cambia, y es su cambio lo que
        # dispara el refresh. Re-renderizar al conectar recupera el modal en vez
        # de dejar la aprobación huérfana hasta su timeout.
        _refrescar_hitl_al_conectar()
        # Pila de avisos: un solo ancla fija y los paneles apilados en flujo. Con
        # dos ``position:fixed`` a offsets fijos (22px / 96px) un toast de varias
        # líneas quedaba debajo del semáforo de preflight.
        # #996: la pila crece hacia ARRIBA desde ``bottom``. Sin tope, un aviso alto (texto largo ya partido)
        # sacaba por arriba del viewport la × de su esquina superior. Acotada al viewport, scrollea.
        with (
            ui.element("div")
            .classes("sc-scroll")
            .style(
                "position:fixed; right:22px; bottom:22px; z-index:1000; width:min(520px, calc(100vw - 44px));"
                "max-height:calc(100vh - 44px); overflow-y:auto;"
                "display:flex; flex-direction:column; align-items:stretch; pointer-events:none;"
            )
        ):
            _ritual_preflight_panel()
            _ritual_loot_result_panel()
            _ritual_feedback_panel()
        _parallax_diagnostico_panel()
        _bodyslide_eleccion_panel()
        _sidebar(active, conflicts, pending, active_section, callbacks, connected, perfil_mo2)
        with (
            ui.element("div")
            .classes("sc-principal")
            .style(
                "position:relative; z-index:2; flex:1; min-width:0; min-height:0; display:flex; flex-direction:column;"
            )
        ):
            _header(active_section, callbacks, identity, search_query)
            with (
                ui.element("div")
                .classes("sc-scroll sc-contenido")
                .style("flex:1; min-height:0; overflow-y:auto; padding:28px 32px 44px;")
            ):
                if active_section not in ("Dashboard", "Panel"):
                    rotulo = next(
                        (traducir("nav." + s["key"]) for s in _NAV if s["key"] == active_section), active_section
                    )
                    ui.html(f"<h1>{_e(rotulo)}</h1>").classes("sc-titulo-pagina")
                if active_section in ("Dashboard", "Panel"):
                    _tablero(active, pending, conflicts, storage, mods, callbacks)
                elif active_section == "Mods":
                    _mods_screen(mods, callbacks, search_query)
                elif active_section == "Conflicts":
                    _conflicts_screen(conflicts_list or [], callbacks, resolved_conflicts or [])
                elif active_section == "Settings":
                    _settings_screen(settings or {}, callbacks)
                elif active_section == "Downloads":
                    _downloads_screen(downloads or {}, callbacks)
                else:
                    _placeholder(active_section, callbacks)


def _tablero(
    active: int,
    pending: int,
    conflicts: int,
    storage: float,
    mods: list[dict[str, Any]],
    callbacks: dict[str, Callable[..., Any]],
) -> None:
    """Reorganiza sólo el Panel. El cofre y el chat conservan sus campos y sus callbacks."""
    with _BloqueConTema("div").classes("sc-tablero") as tablero:
        inicio = ui.element("div").style(_FRAGMENTO)
        with ui.element("div") as mesa:
            with ui.element("section") as herramientas:
                # La confirmación escrita no pertenece a la grilla refrescable.
                if callbacks.get("on_grass") and callbacks.get("leer_grass"):
                    crear_panel_grass(callbacks["on_grass"], callbacks["leer_grass"])
                grilla = ui.element("div").style(_FRAGMENTO)
            with ui.element("div").classes("sc-dos"):
                orden = ui.element("div").style(_FRAGMENTO)
                _asistente_panel(callbacks)
        with ui.element("div").style(_FRAGMENTO) as respaldo:
            _respaldo_y_diagnostico(callbacks)
        pie = ui.element("div").style(_FRAGMENTO)

    def actualizar() -> None:
        empresa = _es_enterprise()
        # El orden del DOM y del teclado coincide en cada tema. Se mueve el mismo
        # cofre, sin reiniciar su consulta ni borrar las rutas que se estén editando.
        mesa.classes(replace="sc-mesa" if empresa else "")
        herramientas.classes(replace="sc-herramientas" if empresa else "")
        if empresa:
            respaldo.move(tablero, 2)
        else:
            respaldo.move(mesa, 1 if get_store().get(CLAVE_TEMA) == HIELO else 0)
        with inicio.clear():
            _hero(active, conflicts, callbacks)
            _stats(active, pending, conflicts, storage)
        with grilla.clear():
            _rituales(callbacks)
        with orden.clear():
            _orden_carga(mods, callbacks)
        with pie.clear():
            if not empresa:
                _filacteria()

    tablero.al_cambiar(CLAVE_TEMA, actualizar)


def _respaldo_y_diagnostico(callbacks: dict[str, Callable]) -> None:
    crear_tarjeta_cofre(
        _cb(callbacks, "on_cofre_estado"),
        _cb(callbacks, "on_cofre_accion"),
        _cb(callbacks, "on_cofre_configurar"),
    )
    nueva_copia = _cb(callbacks, "on_copia_wb")
    if nueva_copia is not None:
        boton_copia_wb(nueva_copia, current_tab_id, _dialogo_fuera_de_paneles)
    _informe_de_crash(callbacks)


def _safe(stats: dict[str, Any], key: str) -> float:
    v = stats.get(key)
    try:
        return float(v.get()) if hasattr(v, "get") else float(v or 0)
    except Exception:
        return 0.0


# ── SIDEBAR ────────────────────────────────────────────────────────────────────
def _sidebar(
    active: int,
    conflicts: int,
    pending: int,
    section: str,
    callbacks: dict[str, Callable],
    connected: bool,
    perfil_mo2: str | None = None,
) -> None:
    counts = {"Mods": active, "Conflicts": conflicts, "Downloads": pending}
    with ui.element("aside").classes("sc-lateral"):
        # Marca: el emblema del Draconato apilado sobre el nombre (el nombre sigue siendo texto).
        ui.html(
            '<div class="sc-marca">'
            f'<div class="sc-marca-empresa">{enterprise.MARCA}Sky-Claw</div>'
            f'<div class="sc-lateral-emblema">{_icon_emblema(tamano=100)}</div>'
            '<div style="min-width:0;">'
            '<div style="font-family:\'Cinzel\',serif; font-weight:800; font-size:20px; letter-spacing:.16em; color:#f1e6cf; line-height:1;">SKY<span style="color:#c8a86a;">·</span>CLAW</div>'
            f"<div style=\"font-family:'EB Garamond',serif; font-style:italic; font-size:12.5px; color:#b3955c; margin-top:4px;\">{_e(traducir('nav.marca'))}</div>"
            "</div></div>"
        )
        # Connection — driven by the real websocket state (Codex review on #208);
        # a hardcoded green pulse would give a false health signal when offline.
        # sc-deco: la clase marcadora de movimiento reducido viaja junto a la
        # animación inline (contrato congelado en test_gui_theme_contracts.py).
        if connected:
            dot = 'class="sc-deco" style="width:9px; height:9px; border-radius:50%; background:#5f9c6b; box-shadow:0 0 9px #5f9c6b; animation:scPulse 2.6s ease-in-out infinite;"'
            border, label, label_color = "rgba(95,156,107,.28)", traducir("nav.conectado"), "#bfcfb6"
        else:
            dot = 'style="width:9px; height:9px; border-radius:50%; background:#857c69;"'
            border, label, label_color = "rgba(200,168,106,.18)", traducir("nav.desconectado"), "#a39a85"
        ui.html(
            f'<div class="sc-conexion" data-conectado="{int(connected)}" style="margin:14px 18px 4px; padding:9px 12px; display:flex; align-items:center; gap:10px; background:rgba(0,0,0,.28); border:1px solid {border}; border-radius:3px;">'
            f"<span {dot}></span>"
            '<div style="flex:1; min-width:0;">'
            f"<div style=\"font-family:'Cinzel',serif; font-size:11px; letter-spacing:.12em; color:{label_color};\">{label}</div>"
            "<div style=\"font-family:'Spline Sans Mono',monospace; font-size:10px; color:#98a08d; margin-top:1px;\">ws://localhost:8765</div>"
            "</div></div>"
        ).classes("sc-daemon")
        perfil_html = _perfil_mo2_html(perfil_mo2)
        if perfil_html:
            ui.html(perfil_html).classes("sc-perfil-activo")
        ui.html('<div class="sc-trenza" aria-hidden="true"></div>')
        # Nav
        with ui.element("nav").classes("sc-lateral-nav").props(f'aria-label="{traducir("nav.principal")}"'):
            ui.html(
                f"<div style=\"font-family:'Cinzel',serif; font-size:10px; font-weight:600; letter-spacing:.28em; color:#a69d88; padding:6px 12px 12px;\">{_e(traducir('nav.titulo'))}</div>"
            )
            on_nav = _cb(callbacks, "on_navigate")
            for item in _NAV:
                _nav_item(item, item["key"] == section, counts.get(item["key"]), on_nav)
        # Cierre limpio (rig MVP 11/12, P21): sin navegador no había otra forma de cerrar el .exe que matarlo.
        on_cerrar = _cb(callbacks, "on_cerrar")
        if on_cerrar is not None:
            # Pie del sidebar (styles.css §16): divisor con rombo y el ghost biselado, que se
            # tiñe de carmesí sólo en hover/foco: es una salida, no una acción de todos los días.
            with ui.element("div").classes("sc-sidebar-pie"):
                ui.html(divisor_linea_html("rgba(200,168,106,.4)"))
                cerrar = (
                    ui.element("button")
                    .classes("sc-btn sc-btn--ghost")
                    .style("width:100%; padding:8px 12px; font-size:11px; letter-spacing:.12em;")
                    .props(f'aria-label="{traducir("nav.salir")}"')
                )
                with cerrar:
                    ui.html(f"{enterprise.icono('salir')}<span>{_e(traducir('nav.salir'))}</span>")
                cerrar.on("click", lambda _=None: _open_cerrar_dialog(on_cerrar))
        # Vitality
        _vitals()


def _open_cerrar_dialog(on_cerrar: Callable) -> None:
    """Confirmación de «Cerrar Sky-Claw» (P21): apaga limpio, salvo con un ritual en curso."""
    card = "width:min(460px, 92vw); max-width:none; padding:22px 24px; color:#e8e2d4;"
    with (
        _dialogo_fuera_de_paneles(traducir("nav.salir")) as dialog,
        ui.element("div").classes(_TARJETA_MODAL).style(card),
    ):
        ui.html(
            f"<div style=\"font-family:'Cinzel',serif; font-weight:700; font-size:15px; letter-spacing:.1em; color:#f1e6cf; margin-bottom:6px;\">{_e(traducir('nav.cierre'))}</div>"
            "<div style=\"font-family:'EB Garamond',serif; font-size:13.5px; color:#c9c0aa; line-height:1.45; margin-bottom:14px;\">"
            f"{_e(traducir('nav.cierre_aviso'))}</div>"
        )
        with ui.element("div").style("display:flex; gap:11px; justify-content:flex-end;"):
            cancel = (
                ui.element("button")
                .classes("sc-btn sc-btn--ghost")
                .style("padding:9px 18px; font-size:12px; letter-spacing:.08em;")
            )
            with cancel:
                ui.html(traducir("nav.cancelar"))
            cancel.on("click", lambda _=None: dialog.close())
            ok = (
                ui.element("button")
                .classes("sc-btn sc-btn--danger")
                .style("padding:9px 18px; font-size:12px; letter-spacing:.08em;")
            )
            with ok:
                ui.html(traducir("nav.cerrar"))

            def _confirm(_: Any = None) -> None:
                dialog.close()
                on_cerrar()

            ok.on("click", _confirm)
    dialog.open()


def _perfil_mo2_html(perfil: str | None) -> str:
    """Seam puro: el perfil de MO2 sobre el que opera ESTA sesión, o ``""`` si no se conoce.

    Es el perfil de la sesión (``AppContext.mo2_profile``, el que usan los
    rituales), no el del escaneo de arranque. Sin dato no se dibuja nada: un
    «Default» inventado le nombraría al operador un perfil que quizá no es.
    """
    nombre = str(perfil or "").strip()
    if not nombre:
        return ""
    return (
        '<div class="sc-perfil" style="margin:8px 18px 0; padding:8px 12px; display:flex; align-items:baseline; gap:9px;'
        ' background:rgba(0,0,0,.28); border:1px solid rgba(200,168,106,.18); border-radius:4px;">'
        f"{enterprise.icono('perfil')}"
        f"<span style=\"flex-shrink:0; font-family:'Spline Sans Mono',monospace; font-size:9.5px; letter-spacing:.14em; color:#a69d88;\">{_e(traducir('nav.perfil'))}</span>"
        f"<span style=\"flex:1; min-width:0; font-family:'Spline Sans Mono',monospace; font-size:11.5px; color:#e6dcc4;"
        f' overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="{_e(nombre)}">{_e(nombre)}</span></div>'
    )


def _nav_item(item: dict[str, str], is_active: bool, count: int | None, on_nav: Callable | None) -> None:
    # El fondo sólo va inline en el ítem activo: el inactivo lo deja a la clase
    # ``sc-nav`` para que su :hover (styles.css) no quede pisado por un inline.
    row_bg = (
        "background:linear-gradient(90deg, rgba(200,168,106,.17), rgba(200,168,106,.04));"
        " box-shadow:inset 0 0 0 1px rgba(200,168,106,.18);"
        if is_active
        else ""
    )
    icon_color = ACCENT_BRIGHT if is_active else "#9a917d"
    label_color = "#f1e6cf" if is_active else "#c4bca8"
    marker = "1" if is_active else "0"
    btn = (
        ui.element("button")
        .classes("sc-nav")
        .style(
            f"position:relative; width:100%; display:flex; align-items:center; gap:13px; padding:11px 14px; margin-bottom:3px;"
            f"border:none; border-radius:4px; cursor:pointer; text-align:left; {row_bg}"
        )
    )
    if is_active:
        btn.props('aria-current="page"')
    if on_nav:
        btn.on("click", lambda _=None, k=item["key"]: on_nav(k))
    # Contador como pastilla: Conflictos lo pinta en carmesí (pide juicio);
    # el resto en oro tenue. Un 0 no se muestra — el sidebar no grita "nada".
    tone = RED_SOFT if item["key"] == "Conflicts" else "#c8b88f"
    edge = "rgba(216,88,78,.45)" if item["key"] == "Conflicts" else "rgba(200,168,106,.28)"
    count_html = (
        f'<span class="sc-cantidad" style="flex-shrink:0; min-width:24px; padding:1px 7px; text-align:center; font-family:\'Spline Sans Mono\',monospace;'
        f' font-size:10.5px; line-height:1.5; color:{tone}; border:1px solid {edge}; border-radius:99px; background:rgba(0,0,0,.28);">{_e(count)}</span>'
        if count
        else ""
    )
    with btn:
        ui.html(
            f'<span style="position:absolute; left:0; top:18%; bottom:18%; width:2.5px; border-radius:2px;'
            f' background:linear-gradient(180deg,#ffd27a,#ff8a24); opacity:{marker}; box-shadow:0 0 12px rgba(255,140,30,.7);"></span>'
            f'<svg viewBox="0 0 24 24" fill="none" stroke="{icon_color}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" width="18" height="18" style="flex-shrink:0;"><path d="{item["d"]}"></path></svg>'
            f'<span class="sc-destino" style="flex:1; min-width:0; font-family:\'Cinzel\',serif; font-size:14px; font-weight:500; letter-spacing:.06em; color:{label_color};">{_e(traducir("nav." + item["key"]))}</span>'
            f"{count_html}"
        ).style(_FRAGMENTO)


def _vitals_html() -> str:
    """Build the inner HTML for the Vitalidad panel from live store telemetry.

    Pure seam (no ``ui.*`` calls, fully testable): reads ``sys_cpu/gpu/ram`` and
    renders the bars, painting "N/D" when a metric is ``None`` (e.g. GPU on a box
    with no NVIDIA GPU/pynvml) instead of a fabricated number. The live timer in
    :func:`render_forge_dashboard` re-runs this via :func:`_vitals_panel` so the
    bars visibly pulse without resetting the chat input.
    """
    store = get_store()
    rows = [
        (traducir("nav.cpu"), store.get(STORE_KEY_CPU), "#7bb888", "#2f5036"),
        (traducir("nav.gpu"), store.get(STORE_KEY_GPU), "#c8a86a", "#6a5026"),
        (traducir("nav.ram"), store.get(STORE_KEY_RAM), "#86b9d4", "#3a5a6a"),
    ]
    bars = "".join(
        f'<div class="sc-recurso" style="margin-bottom:11px;">'
        f'<div style="display:flex; justify-content:space-between; align-items:baseline; margin-bottom:4px;">'
        f"<span style=\"font-family:'EB Garamond',serif; font-size:12.5px; color:#b8b1a0;\">{_e(lbl)}</span>"
        f"<span style=\"font-family:'Spline Sans Mono',monospace; font-size:11px; color:{col};\">{_fmt_pct(val)}</span></div>"
        f'<div style="height:5px; border-radius:3px; background:rgba(255,255,255,.06); overflow:hidden; box-shadow:inset 0 1px 2px rgba(0,0,0,.5);">'
        f'<div style="height:100%; width:{_vital_bar_width(val)}%; border-radius:3px; background:linear-gradient(90deg,{dim},{col}); box-shadow:0 0 8px {col};"></div></div></div>'
        for lbl, val, col, dim in rows
    )
    return (
        '<div class="sc-vitalidad" style="padding:16px 20px 18px; border-top:1px solid rgba(200,168,106,.16);">'
        f"<div style=\"font-family:'Cinzel',serif; font-size:10px; font-weight:600; letter-spacing:.22em; color:#a69d88; margin-bottom:12px;\">{_e(traducir('nav.sistema'))}</div>"
        f"{bars}"
        '<div style="margin-top:14px; display:flex; align-items:center; justify-content:space-between;">'
        "<span style=\"font-family:'Spline Sans Mono',monospace; font-size:10px; color:#a69d88;\">v2.0 · NORDIC</span>"
        '<span style="font-family:\'Noto Sans Runic\',serif; font-size:12px; color:#c8a86a; opacity:.85;" aria-hidden="true">ᛞᚱᚪᚷᚩᚾ</span></div></div>'
    )


@ui.refreshable
def _vitals_panel() -> None:
    """Refreshable wrapper around :func:`_vitals_html` (refreshed by the timer)."""
    ui.html(_vitals_html()).classes("sc-recursos")


def _vitals() -> None:
    _vitals_panel()


def _hud_html() -> str:
    """Build the header's GPU·CPU telemetry HUD from the live store.

    Pure seam (testable): mirrors ``sys_gpu``/``sys_cpu`` as ``"NN%"`` / ``"N/D"``.
    Re-rendered by the live timer via :func:`_hud_panel` so the HUD pulses in step
    with the Vitalidad bars, independent of full page refreshes.
    """
    store = get_store()
    gpu_hud = _fmt_pct(store.get(STORE_KEY_GPU))
    cpu_hud = _fmt_pct(store.get(STORE_KEY_CPU))
    return (
        '<div class="sc-hud" style="display:flex; gap:14px; white-space:nowrap; font-family:\'Spline Sans Mono\',monospace; font-size:10.5px; color:#a69d88;">'
        f'<span>GPU <b style="color:#c8a86a;">{_e(gpu_hud)}</b></span><span>CPU <b style="color:#c8a86a;">{_e(cpu_hud)}</b></span></div>'
    )


@ui.refreshable
def _hud_panel() -> None:
    """Refreshable wrapper around :func:`_hud_html` (refreshed by the timer)."""
    ui.html(_hud_html())


# ── MODO LOCAL (HITL auto-approve toggle) ────────────────────────────────────────
def modo_local_enabled() -> bool:
    """Read THIS client's "Modo local" toggle from per-connection storage.

    Lives in ``app.storage.client`` (server-side, one entry per browser
    connection, auto-cleared on disconnect) so one window's choice never affects
    another client. Falls back to ``False`` (fail-closed) when there is no client
    context — e.g. unit tests or a background task (Codex review on #211).
    """
    try:
        sesion = app.storage.client.get(CLIENT_KEY_AUTO_APPROVE)
    except Exception:
        return False
    return resolver_modo_local(sesion, get_store().get(STORE_KEY_MODO_LOCAL_DEFECTO))


def descargas_auto_enabled() -> bool:
    """True si el operador eligió en Ajustes no confirmar las descargas que él inicia.

    Sólo el booleano ``True`` arma (fail-closed). No hay toggle de sesión: es
    egress de red y se decide en Ajustes, no con un atajo de teclado.
    """
    return get_store().get(STORE_KEY_DESCARGAS_AUTO) is True


def resolver_modo_local(sesion: object, defecto: object) -> bool:
    """Seam puro: la elección explícita de la sesión gana; si no hay, la preferencia persistida.

    ``sesion`` es lo que el toggle (F8) escribió en ESTA conexión, o ``None`` si
    el operador no lo tocó. ``defecto`` es la preferencia de Ajustes. Sólo el
    booleano ``True`` arma la auto-aprobación: cualquier otro valor —ausente,
    string, número— deja el gate pidiendo confirmación (fail-closed).
    """
    if sesion is not None:
        return sesion is True
    return defecto is True


def modo_de_interaccion_del_cliente() -> str:
    """El modo de la etapa 9 que ESTE cliente eligió en la tarjeta de DynDOLOD (H-12); asistido si no eligió.

    Mismo almacén y misma razón que :func:`modo_local_enabled`: ``app.storage.client`` es de la conexión, así que la
    elección de una ventana no cambia el modo de otra. Sin contexto de cliente (tests, tarea de fondo) o con un valor que
    no es un modo exacto del contrato, devuelve el histórico (asistido): nunca adivina ``desatendido``.
    """
    try:
        return modo_de_interaccion_o_defecto(app.storage.client.get(CLIENT_KEY_MODO_DE_INTERACCION))
    except Exception:
        return modo_de_interaccion_o_defecto(None)


def _fijar_modo_de_interaccion(valor: object) -> None:
    # Suppress: sin contexto de cliente (tests / tarea de fondo) no hay dónde persistir la elección.
    with contextlib.suppress(Exception):
        app.storage.client[CLIENT_KEY_MODO_DE_INTERACCION] = modo_de_interaccion_o_defecto(valor)


#: Lo que el operador necesita saber para elegir. El desatendido NO usa el modal de esta ventana: sus aprobaciones
#: (configuración, modal de arranque, etapas previas) viajan por el canal remoto del guard (``CATEGORIA_DYNDOLOD_DESATENDIDO``,
#: no auto-aprobable); sin canal remoto la corrida se corta, no cae a asistido.
_AYUDA_DEL_MODO: dict[str, str] = {
    "asistido": "Vos operás las ventanas de TexGen/DynDOLOD y confirmás aquí.",
    "desatendido": (
        "Sky-Claw opera las ventanas por UI Automation. Las aprobaciones llegan por el canal remoto (Telegram), "
        "no por esta ventana; sin ese canal la corrida se corta."
    ),
}
_ETIQUETA_DEL_MODO: dict[str, str] = {"asistido": "Asistido", "desatendido": "Desatendido"}


@ui.refreshable
def _etapa9_estado_panel() -> None:
    """Progreso de la etapa 9 y cuarentena del broker VFS (P-3c-2): solo lectura, sin veredicto de «colgado».

    Se dibuja solo cuando hay algo que decir: con una corrida en curso y una muestra del latido, y/o con la instancia en
    cuarentena (que se informa también sin corrida). Liberar la cuarentena sigue siendo ``--mode vfs-quarantine`` con
    Sky-Claw cerrado, salvo la del lock huérfano (:func:`_boton_liberar_cuarentena`).
    """
    leer = _ETAPA9_CALLBACKS.get("estado")
    if not callable(leer):
        return
    try:
        estado = leer()
    except Exception:
        return  # un panel informativo nunca rompe el dashboard
    fase = getattr(estado, "fase", None)
    if estado is None or (estado.progreso is None and estado.cuarentena is None and fase is None):
        return
    bloques: list[str] = []
    if fase is not None:
        # #997: lo primero que ve el operador durante el asistido es QUÉ HACER AHORA (y qué no tocar todavía).
        bloques.append(html_del_paso(fase))
    if estado.cuarentena is not None:
        bloques.append(
            "<div style=\"font-family:'EB Garamond',serif; font-size:13px; line-height:1.4; color:#e8b4a0;\">"
            f"{_e(texto_de_cuarentena(estado.cuarentena))}</div>"
        )
    if estado.progreso is not None:
        lineas = "".join(f"<div>{_e(linea)}</div>" for linea in lineas_de_progreso(estado.progreso))
        bloques.append(
            "<div style=\"font-family:'EB Garamond',serif; font-size:13px; line-height:1.5; color:#d8cfb8;\">"
            f"<div style=\"font-family:'Cinzel',serif; font-size:11px; letter-spacing:.14em; color:#c8a86a;\">ETAPA 9 EN CURSO</div>{lineas}</div>"
        )
    alerta = " sc-pergamino--alerta" if estado.cuarentena is not None else ""
    with ui.element("div").classes(f"sc-pergamino sc-guia-viva{alerta}"):
        ui.html("".join(bloques)).style(_FRAGMENTO)
        if estado.cuarentena is not None:
            _boton_liberar_cuarentena(estado.cuarentena)


def _boton_liberar_cuarentena(cuarentena: dict[str, Any]) -> None:
    """«Liberar cuarentena», donde se muestre la cuarentena de MO2: la etapa 9 y «Forjar Cuerpos».

    P12: sólo la del lock huérfano sin trabajos se libera desde acá; el resto, por la CLI. Abre el modal que pide qué
    se verificó: el botón no libera nada.
    """
    liberar = _ETAPA9_CALLBACKS.get("liberar")
    if cuarentena.get("liberable") is not True or not callable(liberar):
        return
    boton = (
        ui.element("button")
        .classes("sc-btn sc-btn--gold")
        .style("align-self:flex-start; padding:8px 16px; font-size:11.5px; letter-spacing:.08em;")
    )
    with boton:
        ui.html("Liberar cuarentena")
    boton.on("click", lambda _=None: _open_liberar_cuarentena_dialog(liberar))


def _evidencia_para_liberar(valor: object) -> str | None:
    """El texto del modal, o ``None`` si está vacío: sin evidencia «Liberar» no llama a nada."""
    texto = valor.strip() if isinstance(valor, str) else ""
    return texto or None


def _open_liberar_cuarentena_dialog(on_liberar: Callable) -> None:
    """Confirmación de «Liberar cuarentena» (rig MVP 2026-12-07, P12).

    El operador confirma que no queda otro Sky-Claw abierto y escribe qué verificó; sin ese texto no se llama a nada
    (el controlador y ``AppContext.liberar_cuarentena_vfs`` vuelven a exigirlo).
    """
    card = "width:min(540px, 92vw); max-width:none; padding:22px 24px; color:#e8e2d4;"
    with (
        _dialogo_fuera_de_paneles("Liberar cuarentena") as dialog,
        ui.element("div").classes(_TARJETA_MODAL).style(card),
    ):
        ui.html(
            "<div style=\"font-family:'Cinzel',serif; font-weight:700; font-size:15px; letter-spacing:.1em; color:#f1e6cf; margin-bottom:6px;\">LIBERAR CUARENTENA</div>"
            "<div style=\"font-family:'EB Garamond',serif; font-size:13.5px; color:#c9c0aa; line-height:1.45; margin-bottom:8px;\">"
            "Un Sky-Claw anterior se cerró sin limpiar y no dejó registrado ningún trabajo, pero pudo haber dejado uno "
            "corriendo.</div>"
            "<div style=\"font-family:'EB Garamond',serif; font-size:13.5px; color:#f0d9a8; line-height:1.45; margin-bottom:14px;\">"
            "<strong>Antes de confirmar, revisá en el Administrador de tareas que no haya otro Sky-Claw abierto ni nada "
            f"que haya lanzado: {QUE_PUDO_QUEDAR_VIVO}</strong></div>"
        )
        evidencia = (
            ui.textarea(
                placeholder="¿Qué verificaste? (obligatorio — p. ej. «el Administrador de tareas no muestra otro Sky-Claw, ni BodySlide ni DynDOLOD»)"
            )
            .props("outlined autogrow dense dark")
            .classes("sc-campo")
            .style("width:100%; margin-bottom:16px;")
        )
        with ui.element("div").style("display:flex; gap:11px; justify-content:flex-end;"):
            cancel = (
                ui.element("button")
                .classes("sc-btn sc-btn--ghost")
                .style("padding:9px 18px; font-size:12px; letter-spacing:.08em;")
            )
            with cancel:
                ui.html("Cancelar")
            cancel.on("click", lambda _=None: dialog.close())
            ok = (
                ui.element("button")
                .classes("sc-btn sc-btn--gold")
                .style("padding:9px 18px; font-size:12px; letter-spacing:.08em;")
            )
            with ok:
                ui.html("Liberar")

            def _confirm(_: Any = None) -> None:
                texto = _evidencia_para_liberar(evidencia.value)
                if texto is None:
                    evidencia.props('error error-message="Escribí qué verificaste para poder liberarla."')
                    return
                on_liberar(texto)
                dialog.close()

            ok.on("click", _confirm)
    dialog.open()


def _usar_asistido() -> None:
    """#9 del Anexo A: con etapas previas faltantes, ofrecer el Asistido desde el principio (no rechazar al final)."""
    _fijar_modo_de_interaccion("asistido")
    _rituales.refresh()


def _selector_de_modo_de_interaccion() -> None:
    """Selector de modo de la etapa 9 (H-12): lo lee ``on_ritual_run`` en el click, con el contexto de este cliente."""

    def _al_cambiar(evento: Any) -> None:
        _fijar_modo_de_interaccion(getattr(evento, "value", None))
        # #997: la guía depende del modo: lo explica y, en Desatendido, faltar etapas previas frena el botón.
        _rituales.refresh()

    (
        ui.toggle(
            {modo: _ETIQUETA_DEL_MODO[modo] for modo in MODOS_DE_INTERACCION},
            value=modo_de_interaccion_del_cliente(),
            on_change=_al_cambiar,
        )
        .classes("sc-toggle")
        # Receta .sc-toggle del tema (mismo seam que el wizard y la Cámara de Ajustes): colores sin clase de Quasar.
        .props("unelevated dense no-caps toggle-color=sc-tema toggle-text-color=sc-tema")
    )


def tab_id_de(client: object) -> str | None:
    """Identidad ESTABLE de la pestaña de ``client``, o ``None`` sin handshake.

    ``tab_id`` y NO ``client.id``: este último es un ``uuid4()`` por instancia y
    cada carga de página crea un Client nuevo, así que scopear por él hacía
    desaparecer el modal al apretar F5 y dejaba la aprobación huérfana en el
    backend hasta su timeout. El ``tab_id`` lo manda el navegador en el
    handshake —por eso NiceGUI tiene ``old_tab_id`` + ``copy_tab`` para migrar
    el storage de la pestaña— y sobrevive la recarga.

    Devuelve ``None`` antes del handshake: no hay identidad todavía y no se
    inventa una. Seam puro para poder testear sin NiceGUI.
    """
    tab_id = getattr(client, "tab_id", None)
    return str(tab_id) if tab_id else None


def current_tab_id() -> str | None:
    """Identidad de ESTA pestaña, o ``None`` sin contexto de cliente.

    P1-7: identifica al dueño de una aprobación HITL. Mismo patrón defensivo que
    :func:`modo_local_enabled` — sin contexto (tests unitarios, task de fondo)
    devuelve ``None``, que :func:`resolve_pending_hitl` mapea a «visible para
    todas».
    """
    try:
        return tab_id_de(ui.context.client)
    except Exception:
        return None


def _set_modo_local(value: bool) -> None:
    # Suppress: no client context (unit tests / background) — nothing to persist.
    with contextlib.suppress(Exception):
        app.storage.client[CLIENT_KEY_AUTO_APPROVE] = bool(value)


def _toggle_auto_approve() -> None:
    """Flip this client's "Modo local" auto-approve flag (per-connection)."""
    _set_modo_local(not modo_local_enabled())


def _on_modo_local_key(e: Any) -> None:
    """F8 toggles Modo local. Guarded so non-F8 keys and key-ups are ignored."""
    action = getattr(e, "action", None)
    if action is None or not getattr(action, "keydown", False) or getattr(action, "repeat", False):
        return
    if str(getattr(e, "key", "")) == "F8":
        _toggle_auto_approve()
        _modo_local_panel.refresh()


@ui.refreshable
def _modo_local_panel() -> None:
    """Header toggle: candado abierto «Modo local» (auto-aprobar) / cerrado «Confirmar» (default).

    When ON, destructive Ritual approvals are auto-granted so the operator at the
    PC isn't prompted each time; OFF shows the Aprobar/Denegar modal. Default OFF
    (fail-closed), per-client, resets on disconnect. Atajo: F8.
    """
    on = modo_local_enabled()
    if on:
        icon, label, color, border, title = (
            _ICON_UNLOCK,
            traducir("nav.local"),
            "#9bbf8e",
            "rgba(95,156,107,.5)",
            traducir("nav.auto"),
        )
    else:
        icon, label, color, border, title = (
            _ICON_LOCK,
            traducir("nav.confirmar"),
            "#a39a85",
            "rgba(200,168,106,.28)",
            traducir("nav.manual"),
        )
    btn = (
        ui.element("button")
        .classes("sc-modo")
        .style(
            f"display:flex; align-items:center; gap:6px; padding:7px 11px; cursor:pointer; border-radius:5px;"
            f"font-family:'Cinzel',serif; font-size:10.5px; letter-spacing:.06em; color:{color};"
            f"background:rgba(62,39,35,.4); border:1px solid {border};"
        )
    )
    btn.props(f'title="{_e(title)}" aria-pressed="{str(on).lower()}" aria-keyshortcuts="F8"')
    btn.on("click", lambda _=None: (_toggle_auto_approve(), _modo_local_panel.refresh()))
    with btn:
        ui.html(f'<span style="display:inline-flex;">{icon}</span><span>{_e(label)}</span><kbd>F8</kbd>').style(
            _FRAGMENTO
        )


# ── HITL APPROVAL MODAL + RITUAL FEEDBACK (store-driven overlays) ─────────────────
def _respond_hitl(request_id: str, approved: bool) -> None:
    """Forward the captured request ID to the page-level guarded callback."""
    fn = _HITL_CALLBACKS.get("respond")
    if callable(fn):
        fn(request_id, approved)


def _hitl_modal_visible(pending: dict[str, Any] | None, active_section: str) -> bool:
    """Seam puro: si corresponde mostrar el modal HITL global.

    En Descargas se suprime: el overlay full-screen taparía la Puerta de
    Aprobación inline, que muestra la misma solicitud con más contexto (la
    URL de la descarga, que el modal no tiene) — review Codex #224.
    """
    return bool(pending) and active_section != "Downloads"


def _refrescar_al_conectar() -> None:
    """Handler del handshake: re-renderiza TODO lo que el shell resuelve por dueño de pestaña.

    Antes del handshake ``current_tab_id()`` es ``None``, así que el primer render
    tras un F5 no ve ni la aprobación HITL, ni la acción de resume ni el resumen
    estructurado de LOOT ni el informe de crash que le pertenecen a esta pestaña. El modal, la
    grilla de rituales, el panel de LOOT y el informe son los refreshables que leen ese estado (ancla
    que los enumera en test_ritual_en_curso.py).
    """
    _hitl_modal_panel.refresh()
    _rituales.refresh()
    _ritual_loot_result_panel.refresh()
    _informe_de_crash.refresh()


def _refrescar_hitl_al_conectar() -> None:
    """Re-renderiza el modal HITL cuando la pestaña completa su handshake.

    ``tab_id`` recién existe después del handshake (NiceGUI lo setea con el
    valor que manda el navegador), pero el contenido de la página se construye
    antes. Sin este re-render, un F5 con una aprobación pendiente resolvía la
    identidad como ``None`` en el único render que ocurre, y el modal no volvía
    a aparecer nunca — el store no cambia, y es su cambio lo que dispara el
    refresh.

    Se registra UNA sola vez por cliente (``app.storage.client``): un handler
    de ``on_connect`` que se apila en cada re-render nunca se libera solo, y
    ``main_page`` (``@ui.refreshable``) re-ejecuta este render en cada cambio de
    ~10 claves distintas del store durante la vida de la pestaña.

    Suprime: sin contexto de cliente (tests unitarios) no hay nada que enganchar.
    """
    with contextlib.suppress(Exception):
        client_storage = app.storage.client
        if client_storage.get(_HITL_RECONNECT_HOOK_KEY):
            return
        client_storage[_HITL_RECONNECT_HOOK_KEY] = True
        ui.context.client.on_connect(_refrescar_al_conectar)


def _es_descarga(pending: dict[str, Any]) -> bool:
    """Una solicitud es egress de red por categoría o —envelope legacy sin categoría— por traer URL."""
    return str(pending.get("category", "")) == "download" or bool(pending.get("url"))


def _hitl_tip(pending: dict[str, Any]) -> str:
    """Seam puro: el atajo que el modal puede sugerir para ESTA solicitud, o ``""``.

    El tip tiene que ser cierto: sólo ``tool_execution`` se auto-aprueba con
    «Modo local» y sólo las descargas con su preferencia. El resto de las
    categorías que el puente estaciona (promoción de sandbox, confirmaciones de
    DynDOLOD) nunca se auto-aprueban, así que prometerles un atajo sería mentir.
    """
    if _es_descarga(pending):
        return "Tip: para no confirmar las descargas que iniciás vos con «Instalar», Ajustes → Aprobaciones."
    if str(pending.get("category", "")) == "tool_execution":
        return (
            "Tip: activá «Modo local» (F8) para no aprobar cada acción mientras estés en la PC; "
            "para dejarlo fijo, Ajustes → Aprobaciones."
        )
    return ""


def _hitl_solicitud_html(pending: dict[str, Any]) -> str:
    """Seam puro: el cuerpo de UNA solicitud HITL. Sólo lo usa :func:`_edicto`.

    * Lacre + rótulo de categoría: una descarga es salida a internet (cera azul, el cuervo mensajero); el
      resto, una acción sobre la instalación (cera roja, el martillo). El rótulo es la señal y el lacre sólo
      lo acompaña.
    * Motivo en prosa y, aparte, lo técnico (detalle y URL) en una caja mono que
      se escanea de un vistazo. Todo escapado: son textos que eligió un tercero.
    """
    reason = str(pending.get("reason", "") or "Esta acción requiere tu aprobación.")
    lacre, emblema, rotulo = (
        ("red", "cuervo", "DESCARGA DE RED")
        if _es_descarga(pending)
        else ("instalacion", "martillo", "ACCIÓN SOBRE TU INSTALACIÓN")
    )
    lineas_tecnicas = "".join(
        f'<div class="{clase}">{_e(texto)}</div>'
        for texto, clase in (
            (str(pending.get("detail", "") or ""), ""),
            (str(pending.get("url", "") or ""), "sc-edicto-origen"),
        )
        if texto
    )
    caja_tecnica = f'<div class="sc-edicto-detalle">{lineas_tecnicas}</div>' if lineas_tecnicas else ""
    return (
        f'<div class="sc-edicto-cuerpo"><span class="sc-lacre sc-lacre--{lacre}">{emblema_html(emblema, 46)}</span>'
        f'<div class="sc-edicto-texto"><div class="sc-edicto-rotulo">{rotulo}</div>'
        f'<div class="sc-edicto-motivo">{_e(reason)}</div>{caja_tecnica}</div></div>'
    )


def _edicto(
    pending: dict[str, Any],
    on_respond: Callable[[str, bool], Any] | None,
    *,
    titulo: str = "",
    tip: str = "",
) -> None:
    """Una solicitud de aprobación, igual en toda superficie que la muestre: pergamino, lacre y sus dos botones.

    La consumen el modal global y la Puerta de Descargas (ancla que enumera los llamadores en
    test_pantallas_forge.py): antes cada uno armaba lo suyo y el modal no mostraba el origen de la descarga.
    """
    rid = str(pending.get("request_id") or "")
    with ui.element("div").classes("sc-pergamino sc-edicto"):
        if titulo:
            ui.html(f'<div class="sc-edicto-titulo">{_ICON_SHIELD_CHECK}<span>{_e(titulo)}</span></div>')
        ui.html(_hitl_solicitud_html(pending))
        if tip:
            ui.html(f'<div class="sc-edicto-tip">{_e(tip)}</div>')
        if on_respond is not None:
            with ui.element("div").classes("sc-edicto-pie"):
                denegar = ui.element("button").classes("sc-btn sc-btn--danger").style("padding:9px 18px;")
                denegar.on("click", lambda _=None: on_respond(rid, False))
                with denegar:
                    ui.html("Denegar")
                aprobar = ui.element("button").classes("sc-btn sc-btn--gold").style("padding:9px 18px;")
                aprobar.on("click", lambda _=None: on_respond(rid, True))
                with aprobar:
                    ui.html("Aprobar")


@ui.refreshable
def _hitl_modal_panel() -> None:
    """Overlay asking the operator to approve/deny a destructive Ritual.

    Rendered only while ``pending_hitl`` is set (the GUI HITL bridge parks it
    there when Modo local is off) and the active section is not Downloads —
    there the inline gate takes over. Buttons forward the decision through the
    ``on_hitl_respond`` callback; the guard's timeout still auto-denies.
    """
    # P1-7: la aprobación de ESTE cliente (la del Ritual que él lanzó), o una sin
    # dueño. Nunca la de otra pestaña: era accionable desde cualquier sesión.
    pending = resolve_visible_pending_hitl(get_store(), current_tab_id())
    if not _hitl_modal_visible(pending, str(get_store().get("active_section") or "")):
        return
    overlay = (
        "position:fixed; inset:0; z-index:1000; display:flex; align-items:center; justify-content:center;"
        "background:rgba(7,9,12,.72); backdrop-filter:blur(3px);"
    )
    with (
        ui.element("div").style(overlay),
        ui.element("div").style("width:min(580px, 92vw); max-height:92vh; overflow-y:auto; padding:14px;"),
    ):
        _edicto(pending, _respond_hitl, titulo="APROBACIÓN REQUERIDA", tip=_hitl_tip(pending))


def _resume_disponible() -> bool:
    """True si el page cableó el callback de resume (sin él no se ofrece el botón)."""
    return callable(_RITUAL_RESUME_CALLBACKS.get("resume"))


def _despachar_resume(accion: dict[str, Any]) -> None:
    """ÚNICO camino por el que la vista despacha una acción de resume (toast y tarjeta).

    Cierra el aviso y transporta ``tool_key``/``payload`` tal como los derivó el
    seam de ownership: la vista no decide qué intención se despacha (F-001), y el
    ``tool_key`` sale del envelope de la corrida, nunca de un literal (R-005).
    """
    fn = _RITUAL_RESUME_CALLBACKS.get("resume")
    # El payload viaja tal como lo derivó el seam (ancla AST en test_resume_etapa6_asistida.py).
    payload_de_la_accion = dict(accion.get("payload") or {})
    # Cierra el aviso, pero NO consume el resultado propio: eso lo hace
    # ``run_ritual`` después de sus guards. Si el runner rechaza el resume
    # (single-flight tomado, daemon no listo) la acción tiene que seguir ahí.
    get_store().set(STORE_KEY_RITUAL_FEEDBACK, None)
    if callable(fn):
        fn(str(accion.get("tool_key", "")), payload_de_la_accion)


@ui.refreshable
def _ritual_feedback_panel() -> None:
    """Dismissible toast (bottom-right) showing the last Ritual's result.

    F-001 (post-D2): cuando el RESULTADO estructural dice
    ``needs_deployment`` (flag, nunca texto), el toast además ofrece la acción
    explícita "Continuar DynDOLOD" — que despacha ``generate_lods`` con
    ``run_texgen=False`` por el MISMO dispatcher, sin tocar el service desde
    la vista y sin duplicar lógica de handoff.
    """
    fb = get_store().get(STORE_KEY_RITUAL_FEEDBACK)
    if not fb:
        return
    text = str(fb.get("text", ""))
    kind = str(fb.get("type", "info"))
    accent = {"positive": GREEN, "negative": RED, "warning": "#e0b341"}.get(kind, ACCENT)
    # #996: ``overflow-wrap:anywhere`` se hereda, así que una ruta o una tupla COM sin espacios ya no
    # fija el ancho mínimo de ningún hermano de la ×, y la × (``sc-dismiss``, que no se encoge) queda adentro.
    wrap = (
        "margin-top:10px; pointer-events:auto; display:flex; align-items:flex-start; gap:10px;"
        "padding:14px 14px 14px 18px; color:#e8e2d4; overflow-wrap:anywhere;"
        f"--sc-tono:{accent};"
    )
    with ui.element("div").classes("sc-placa sc-aviso").style(wrap):
        ui.html(
            f'<span style="width:8px; height:8px; margin-top:5px; flex-shrink:0; border-radius:50%; background:{accent}; box-shadow:0 0 7px {accent};"></span>'
            f"<span style=\"flex:1; min-width:0; font-family:'EB Garamond',serif; font-size:14px; line-height:1.5;\">{_e(text)}</span>"
        ).style(_FRAGMENTO)
        # F-001: la acción de Resume se deriva del dict ESTRUCTURAL del último
        # resultado — el panel no parsea el message ni decide por strings.
        # R-004/R-005: se resuelve por el seam de ownership — sólo la pestaña
        # dueña la ve — y el tool_key sale del envelope publicado por la
        # corrida, nunca de un literal acá (ancla AST en test_resume_hardening).
        accion = resolve_ritual_resume_action(get_store(), current_tab_id())
        if accion is not None:
            detalle = _e(str(accion.get("detail", "")))
            if _resume_disponible():
                r = (
                    ui.element("button")
                    .classes("sc-btn sc-btn--gold")
                    .style("margin-top:0; padding:6px 12px; font-size:11px; letter-spacing:.06em;")
                )
                r.on("click", lambda _=None, a=accion: _despachar_resume(a))
                with r:
                    ui.html(str(accion.get("label", "Continuar")))
                if detalle:
                    # El detalle lo redacta el seam y ya dice QUÉ falta y SOBRE QUÉ
                    # artefacto. El rótulo «TexGen Output listo en:» era de la etapa 9 y
                    # se imprimía sobre cualquier tool con acción de resume — con la
                    # etapa 6 habría anunciado un TexGen inexistente junto a un .esp.
                    # El wrapper de ``ui.html`` es el ítem de la fila: reparte el ancho con el texto (#996). Con el
                    # ancho de su contenido, un ``texgen_mod_path`` largo empujaba la × fuera del aviso.
                    ui.html(
                        f"<div style=\"font-family:'EB Garamond',serif; font-size:11px; color:#a69d88; line-height:1.3;\">"
                        f"{detalle}</div>"
                    ).style("flex:1; min-width:0")
        x = ui.element("button").props('aria-label="Cerrar aviso del ritual"').classes("sc-dismiss")
        x.on(
            "click",
            # La × cierra el AVISO, no la acción: «Ya construí el parche — verificar»
            # y «Continuar DynDOLOD» son controles obligatorios del flujo y siguen
            # disponibles en la tarjeta del ritual hasta que se despachen o una
            # corrida nueva de esta pestaña los reemplace.
            lambda _=None: (
                get_store().set(STORE_KEY_RITUAL_FEEDBACK, None),
                _ritual_feedback_panel.refresh(),
            ),
        )
        with x:
            ui.html("&times;")


@ui.refreshable
def _ritual_loot_result_panel() -> None:
    """Resumen estructurado del último sort de LOOT para esta pestaña (H-02).

    Expone en lenguaje claro las mismas claves que el agente LLM recibe de
    ``LootSortingService`` (``outcome``, ``failure_reason``, ``masterlist``,
    ``rolled_back``/``rollback_vetoed`` + ``snapshots``, ``loot_log`` y
    ``verification``), respetando el aislamiento multi-owner por pestaña.
    """
    resumen = resolve_loot_resultado(get_store(), current_tab_id())
    if resumen is None:
        return
    accent = {
        "positive": GREEN,
        "warning": "#e0b341",
        "negative": RED,
        "critical": "#ff4d4d",
    }.get(resumen.tono, ACCENT)
    wrap = (
        "margin-top:10px; pointer-events:auto; display:flex; align-items:flex-start; gap:10px;"
        "padding:14px 14px 14px 18px; color:#e8e2d4; overflow-wrap:anywhere;"
        f"--sc-tono:{accent};"
    )
    bloques: list[str] = [
        f"<div style=\"font-family:'Cinzel',serif; font-weight:600; font-size:12.5px; letter-spacing:.06em; color:{_tono_de_texto(accent)};\">{_e(resumen.titulo)}</div>"
    ]
    if resumen.motivo_fallo:
        bloques.append(
            f"<div style=\"margin-top:4px; font-family:'Spline Sans Mono',monospace; font-size:11px; color:#f0b6a8;\">Motivo: {_e(resumen.motivo_fallo)}</div>"
        )
    if resumen.detalle:
        bloques.append(
            f"<div style=\"margin-top:4px; font-family:'EB Garamond',serif; font-size:13.5px; color:#dcd4c2; line-height:1.4;\">{_e(resumen.detalle)}</div>"
        )
    if resumen.aviso_historial:
        bloques.append(
            f"<div style=\"margin-top:4px; font-family:'EB Garamond',serif; font-size:12.5px; color:#e0b341; line-height:1.4;\">{_e(resumen.aviso_historial)}</div>"
        )
    if resumen.rollback_vetado:
        bloques.append(
            "<div style=\"margin-top:6px; padding:6px 8px; border-radius:4px; background:rgba(180,35,35,.22); border:1px solid #ff4d4d66; font-family:'EB Garamond',serif; font-size:12.5px; color:#ffd1c7;\">"
            "<strong>Rollback automático vetado:</strong> Sky-Claw no tocó tus archivos para evitar pisar una escritura en curso. Restaurá manualmente desde los backups indicados abajo.</div>"
        )
    elif resumen.restaurado:
        bloques.append(
            "<div style=\"margin-top:5px; font-family:'Spline Sans Mono',monospace; font-size:11px; color:#9bbf8e;\">Archivos del perfil restaurados automáticamente al estado previo.</div>"
        )
    if resumen.snapshots:
        items_snap = "".join(f"<li>{_e(orig)} &larr; <code>{_e(snap)}</code></li>" for orig, snap in resumen.snapshots)
        bloques.append(
            "<div style=\"margin-top:6px; font-family:'Spline Sans Mono',monospace; font-size:10.5px; color:#d8c69a;\">"
            f'<div>Backups disponibles:</div><ul style="margin:3px 0 0 16px; padding:0;">{items_snap}</ul></div>'
        )
    if resumen.masterlist_acciones:
        resumen_ml = ", ".join(f"{_e(k)}: {_e(v)}" for k, v in resumen.masterlist_acciones)
        bloques.append(
            f"<div style=\"margin-top:5px; font-family:'Spline Sans Mono',monospace; font-size:10.5px; color:#a89c80;\">Masterlist: {resumen_ml}</div>"
        )
    for aviso in resumen.masterlist_avisos:
        bloques.append(
            f"<div style=\"margin-top:3px; font-family:'EB Garamond',serif; font-size:12px; color:#e0b341;\">Aviso masterlist: {_e(aviso)}</div>"
        )
    if resumen.plugins_sucios:
        items_sucios = "".join(
            f"<li>{_e(plug)} (ITM {itm}, UDR {udr}, NAV {nav})</li>"
            for plug, itm, udr, nav, _util in resumen.plugins_sucios[:5]
        )
        extra_sucios = f"<li>… y {len(resumen.plugins_sucios) - 5} más</li>" if len(resumen.plugins_sucios) > 5 else ""
        bloques.append(
            "<div style=\"margin-top:6px; font-family:'Spline Sans Mono',monospace; font-size:10.5px; color:#e0b341;\">"
            f"<div>Plugins sucios confirmados ({len(resumen.plugins_sucios)}, limpiar con SSEEdit):</div>"
            f'<ul style="margin:3px 0 0 16px; padding:0;">{items_sucios}{extra_sucios}</ul></div>'
        )
    if resumen.bash_tags_plugins:
        items_tags = "".join(
            f"<li>{_e(plug)}: {_e(', '.join(tags))}</li>" for plug, tags in resumen.bash_tags_plugins[:5]
        )
        extra_tags = (
            f"<li>… y {len(resumen.bash_tags_plugins) - 5} más</li>" if len(resumen.bash_tags_plugins) > 5 else ""
        )
        bloques.append(
            "<div style=\"margin-top:5px; font-family:'Spline Sans Mono',monospace; font-size:10.5px; color:#b8ad94;\">"
            f"<div>Bash Tags recomendados ({len(resumen.bash_tags_plugins)}):</div>"
            f'<ul style="margin:3px 0 0 16px; padding:0;">{items_tags}{extra_tags}</ul></div>'
        )
    for aviso_tel in resumen.telemetria_avisos:
        bloques.append(
            f"<div style=\"margin-top:3px; font-family:'EB Garamond',serif; font-size:12px; color:#e0b341;\">Aviso telemetría: {_e(aviso_tel)}</div>"
        )
    notas_tel: list[str] = []
    if resumen.sin_verificar_crc > 0:
        notas_tel.append(f"{resumen.sin_verificar_crc} plugin(s) sin verificar CRC")
    if resumen.tags_condicionales_omitidos > 0:
        notas_tel.append(f"{resumen.tags_condicionales_omitidos} tag(s) condicionales omitidos")
    if notas_tel:
        bloques.append(
            f"<div style=\"margin-top:3px; font-family:'Spline Sans Mono',monospace; font-size:10px; color:#a69d88;\">Telemetría: {' · '.join(notas_tel)}</div>"
        )
    lineas_log = resumen.log_fatales or resumen.log_errores
    if lineas_log:
        items_log = "".join(f"<li>{_e(linea)}</li>" for linea in lineas_log[:3])
        bloques.append(
            "<div style=\"margin-top:6px; font-family:'Spline Sans Mono',monospace; font-size:10.5px; color:#f0b6a8;\">"
            f'<div>Log de LOOT:</div><ul style="margin:3px 0 0 16px; padding:0;">{items_log}</ul></div>'
        )
    partes_verif: list[str] = []
    if resumen.verificacion_testigo:
        partes_verif.append(f"testigo={_e(resumen.verificacion_testigo)}")
    if resumen.plugins_activos_preservados is not None:
        estado_act = "sí" if resumen.plugins_activos_preservados else "no"
        partes_verif.append(f"plugins activos preservados={estado_act}")
    if partes_verif:
        bloques.append(
            f"<div style=\"margin-top:5px; font-family:'Spline Sans Mono',monospace; font-size:10px; color:#a69d88;\">Verificación: {' · '.join(partes_verif)}</div>"
        )
    on_habilitar = _CUTOVER_CALLBACKS.get("habilitar") if resumen.cutover_requerido else None
    on_recuperar = _CUTOVER_CALLBACKS.get("recuperar") if resumen.reserva_pendiente else None
    with ui.element("div").classes("sc-placa sc-aviso").style(wrap):
        with ui.element("div").style("flex:1; min-width:0;"):
            ui.html(f'<div style="flex:1; min-width:0;">{"".join(bloques)}</div>')
            if on_habilitar is not None:
                # P11: usuario nuevo sin la autoridad de load-order. El botón abre la confirmación; no habilita solo.
                habilitar = (
                    ui.element("button")
                    .classes("sc-btn sc-btn--gold")
                    .style("margin-top:10px; padding:8px 16px; font-size:12px; letter-spacing:.08em;")
                )
                with habilitar:
                    ui.html("Habilitar orden de carga")
                habilitar.on("click", lambda _=None, cb=on_habilitar: _open_habilitar_orden_dialog(cb))
            if on_recuperar is not None:
                # P24 (rig MVP 10/12): una corrida anterior dejó la reserva pendiente. El botón abre la confirmación
                # con evidencia; la primitiva vuelve a exigir token, ausencia de lease y nada en vuelo.
                recuperar = (
                    ui.element("button")
                    .classes("sc-btn sc-btn--gold")
                    .style("margin-top:10px; padding:8px 16px; font-size:12px; letter-spacing:.08em;")
                )
                with recuperar:
                    ui.html("Recuperar orden de carga")
                recuperar.on("click", lambda _=None, cb=on_recuperar: _abrir_recuperacion(cb))
        x = ui.element("button").props('aria-label="Cerrar resumen de LOOT"').classes("sc-dismiss")
        x.on(
            "click",
            lambda _=None: (
                clear_loot_result_owned(get_store(), current_tab_id()),
                _ritual_loot_result_panel.refresh(),
            ),
        )
        with x:
            ui.html("&times;")


@ui.refreshable
def _ritual_preflight_panel() -> None:
    """Semáforo de preflight del último Ritual, como panel dismissible (T-16b).

    Renderiza el reporte que el dispatch adjuntó (``result["preflight"]``) con
    :func:`create_preflight_panel` — hoy solo el sort de LOOT corre preflight. Un
    reporte rojo significa que el gate de ``loot_service`` ya frenó el sort; este
    panel lo hace visible. Se muestra solo mientras ``ritual_preflight`` esté set;
    el botón ``×`` lo limpia (mismo patrón que :func:`_ritual_feedback_panel`).
    """
    report = get_store().get(STORE_KEY_RITUAL_PREFLIGHT)
    if not report:
        return
    # #996: mismo arreglo que el aviso del ritual: la fila parte palabras largas y la × no se encoge.
    tono = {"red": RED, "yellow": "#e0b341", "green": GREEN}.get(str(report.get("status") or "green"), ACCENT)
    wrap = (
        "margin-top:10px; pointer-events:auto; display:flex; align-items:flex-start; gap:8px; overflow-wrap:anywhere;"
        f"padding:16px 14px 16px 20px; --sc-tono:{tono};"
    )
    with ui.element("div").classes("sc-placa sc-aviso").style(wrap):
        with ui.element("div").style("flex:1; min-width:0;"):
            create_preflight_panel(report)
        x = ui.element("button").props('aria-label="Cerrar semáforo de preflight"').classes("sc-dismiss")
        x.on(
            "click",
            lambda _=None: (get_store().set(STORE_KEY_RITUAL_PREFLIGHT, None), _ritual_preflight_panel.refresh()),
        )
        with x:
            ui.html("&times;")


def _render_parallax_elegibilidad(entrada: dict[str, Any]) -> None:
    """Presenta el informe del dispatcher con etiquetas de texto, incluidas las rutas y razones del disco."""
    if entrada.get("evaluando"):
        ui.label("Evaluando elegibilidad…").props('role="status"')
        return

    resultado = entrada["resultado"]
    alcance = resultado.get("alcance")
    if alcance:
        ui.label(str(alcance)).classes("text-sm font-semibold").style("color:#e7d6ad;")
    if not resultado["success"]:
        ui.label(resultado["message"] or "No se pudo completar la evaluación.")
        return

    ui.label("SI · Una forma elegible usaría la textura. Este análisis no verifica su aspecto en el juego.")
    ui.label("NO · El análisis no encontró un uso elegible. La razón aparece junto a la textura.")
    ui.label("NO_VERIFICADO · Faltan datos, por ejemplo si las mallas están dentro de un .bsa.")
    texturas = resultado.get("texturas", [])
    total = resultado.get("n_texturas", len(texturas))
    resumen = f"{total} textura(s) evaluadas."
    if perfil := resultado.get("perfil"):
        resumen = f"Perfil «{perfil}» · {resumen}"
    if resultado.get("truncado"):
        resumen += f" Se muestran {len(texturas)}."
    ui.label(resumen).classes("font-semibold")
    for textura in texturas:
        with ui.column().classes("gap-0 w-full").style("margin-top:8px; overflow-wrap:anywhere;"):
            ui.label(f"{textura['efecto']} · {textura['ruta_de_salida']}").classes("font-semibold")
            ui.label(textura["razon"])
            mallas = textura.get("mallas", [])
            if mallas:
                ui.label("Mallas: " + ", ".join(mallas)).classes("text-xs")
                if textura.get("n_mallas", len(mallas)) > len(mallas):
                    ui.label(f"Se muestran {len(mallas)} de {textura['n_mallas']} mallas.").classes("text-xs")


@ui.refreshable
def _parallax_diagnostico_panel() -> None:
    """Diagnóstico o elegibilidad de parallax de esta pestaña, como panel descartable.

    Se muestra solo mientras la pestaña tenga un diagnóstico vigente en su slot del store; el botón ``×`` limpia SOLO ese slot. El texto
    (nombres de mods y rutas que eligió un tercero) se dibuja con ``ui.label``, que lo escapa: nunca como HTML.
    """
    entrada = diagnostico_parallax_de(get_store(), current_tab_id())
    if not entrada:
        return
    elegibilidad = entrada.get("elegibilidad", False)
    titulo = "Elegibilidad de parallax" if elegibilidad else "Diagnóstico de parallax"
    wrap = (
        "position:fixed; right:22px; top:84px; z-index:1000; width:min(560px, calc(100vw - 44px));"
        "padding:16px 12px 16px 18px; display:flex; align-items:flex-start; gap:8px; overflow-wrap:anywhere;"
    )
    card = "flex:1; min-width:0; max-height:66vh; overflow:auto;"
    with ui.element("div").classes("sc-placa sc-aviso").style(wrap):
        with ui.element("div").style(card):
            ui.label(f"{titulo} · {entrada.get('mod', '')}").style(
                "font-family:'Cinzel',serif; font-weight:700; font-size:13px; letter-spacing:.12em; color:#e7d6ad; margin-bottom:8px;"
            )
            if elegibilidad:
                _render_parallax_elegibilidad(entrada)
            else:
                for linea in lineas_del_diagnostico_parallax(entrada.get("resultado")):
                    ui.label(linea).style("font-size:12.5px; line-height:1.5; color:#cfc5ad; word-break:break-word;")
        x = ui.element("button").props('aria-label="Cerrar informe de parallax"').classes("sc-dismiss")
        x.on(
            "click",
            lambda _=None: (
                limpiar_diagnostico_parallax(get_store(), current_tab_id()),
                _parallax_diagnostico_panel.refresh(),
            ),
        )
        with x:
            ui.html("&times;")


@ui.refreshable
def _informe_de_crash(callbacks: dict[str, Callable]) -> None:
    crear_informe_de_crash(
        diagnostico_crash_de(get_store(), current_tab_id()),
        on_diagnosticar=_cb(callbacks, "on_crash_diagnosticar"),
        on_cerrar=lambda: limpiar_diagnostico_crash(get_store(), current_tab_id()),
    )


def _bodyslide_choques(vista: dict[str, Any], texto: str) -> None:
    """D-N7: por cada clave en conflicto, un botón por outfit candidato; el clic guarda ese ganador.

    Son botones y no un radio para que lo marcado salga SIEMPRE de lo guardado: un guardado fallido no
    deja la vista mostrando una elección que no existe. Los nombres son de terceros: van como texto.
    """
    if vista["error_de_choques"]:
        ui.label(vista["error_de_choques"]).style(texto + " color:#e08a7a;")
    if vista["sin_clave_comun"]:
        ui.label(
            "Estos outfits escriben la misma malla sin una clave común: elegir un ganador no alcanza. "
            "Desactivá uno de los mods."
        ).style(texto + " color:#e08a7a;")
        for linea in vista["sin_clave_comun"]:
            ui.label(linea).style(texto)
    if not vista["choques"]:
        return
    ui.label("Outfits que escriben la misma malla: elegí cuál gana en cada una.").style(texto)
    if not vista["construccion_habilitada"]:
        ui.label("La elección se guarda para cuando construir desde Sky-Claw esté habilitado.").style(
            texto + " font-size:11.5px; color:#a69d88;"
        )
    on_ganador = _BODYSLIDE_CALLBACKS.get("ganador")
    grupo = vista["grupo"]
    for choque in vista["choques"]:
        clave = choque["clave"]
        ui.label(clave).style(texto + " font-weight:700;")
        if choque["aviso"]:
            ui.label(choque["aviso"]).style(texto + " color:#e0b26a;")
        with ui.element("div").style("display:flex; gap:6px; flex-wrap:wrap;"):
            for outfit in choque["candidatos"]:
                elegido = outfit == choque["marcado"]
                # Dos construcciones con clases literales: el contrato de tema (C2) las lee por AST.
                if elegido:
                    ganador = (
                        ui.element("button").classes("sc-btn sc-btn--gold").style("padding:6px 10px; font-size:11px;")
                    )
                    boton, rotulo = ganador, f"✓ {outfit}"
                else:
                    candidato = (
                        ui.element("button").classes("sc-btn sc-btn--ghost").style("padding:6px 10px; font-size:11px;")
                    )
                    boton, rotulo = candidato, outfit
                with boton:
                    ui.label(rotulo)
                boton.on(
                    "click",
                    lambda _=None, clave=clave, outfit=outfit: (
                        on_ganador(grupo, clave, outfit) if on_ganador is not None else None
                    ),
                )
                if vista["guardando"]:
                    boton.props("disabled")


#: El recuadro de lo que hay que resolver antes de construir, dentro de «Forjar Cuerpos».
_RECUADRO_DE_TRABA = (
    "display:flex; flex-direction:column; align-items:flex-start; gap:8px; padding:10px 12px;"
    "border-left:3px solid #e0b26a; background:rgba(224,178,106,.08);"
)
_TEXTO_DE_TRABA = " color:#ecd3a4; overflow-wrap:anywhere;"


def _bodyslide_cuarentena(texto: str) -> None:
    """La cuarentena de MO2 en «Forjar Cuerpos»: el corte que traba a BodySlide suele dejarla, y también frena.

    Es la MISMA lectura y el mismo botón que en la etapa 9. Se actualiza sola, con temporizador propio que muere con el
    panel, y redibuja SOLO si cambió: el texto puede traer un comando que el usuario está seleccionando para copiar.
    Redibujar toda la elección le borraría además el preset que está por elegir.
    """
    caja = ui.element("div").style(_FRAGMENTO)
    dibujada: list[dict[str, Any] | None] = [None]

    def _actualizar() -> None:
        leer = _ETAPA9_CALLBACKS.get("estado")
        if not callable(leer):
            return
        try:
            cuarentena = getattr(leer(), "cuarentena", None)
        except Exception:
            return  # un panel informativo nunca rompe el dashboard: queda lo que ya se mostraba
        if cuarentena == dibujada[0]:
            return
        dibujada[0] = cuarentena
        caja.clear()
        if cuarentena is None:
            return
        with caja, ui.element("div").style(_RECUADRO_DE_TRABA):
            ui.label(texto_de_cuarentena(cuarentena)).style(texto + _TEXTO_DE_TRABA)
            _boton_liberar_cuarentena(cuarentena)

    _actualizar()
    ui.timer(LIVE_REFRESH_SECONDS, _actualizar)


def _bodyslide_traba(texto: str) -> None:
    """Arriba de la elección: qué dejó pendiente BodySlide, qué hacer y, si se puede resolver acá, el botón.

    El botón no toca nada: abre la confirmación. Los mensajes traen rutas del usuario: van como texto, no como HTML.
    """
    traba = traba_de_bodyslide(get_store())
    if traba is None:
        return
    on_restaurar = _BODYSLIDE_CALLBACKS.get("restaurar")
    on_descartar = _BODYSLIDE_CALLBACKS.get("descartar_avisos")
    with ui.element("div").style(_RECUADRO_DE_TRABA):
        for mensaje in traba["mensajes"]:
            ui.label(mensaje).style(texto + _TEXTO_DE_TRABA)
        with ui.element("div").style("display:flex; gap:8px; flex-wrap:wrap;"):
            if traba["restaurable"] and on_restaurar is not None:
                restaurar = (
                    ui.element("button").classes("sc-btn sc-btn--gold").style("padding:8px 10px; font-size:11px;")
                )
                with restaurar:
                    ui.html(TEXTO_DEL_BOTON)
                restaurar.on("click", lambda _=None: _open_restaurar_bodyslide_dialog(on_restaurar))
            if hay_avisos_de_bodyslide(get_store()) and on_descartar is not None:
                entendido = (
                    ui.element("button").classes("sc-btn sc-btn--ghost").style("padding:8px 10px; font-size:11px;")
                )
                with entendido:
                    ui.html("Entendido")
                entendido.on("click", lambda _=None: on_descartar())


def _open_restaurar_bodyslide_dialog(on_restaurar: Callable) -> None:
    """Confirmación de «Volver a la configuración anterior» de BodySlide.

    Pide confirmar y no evidencia: que BodySlide esté cerrado y que la corrida cortada haya terminado lo comprueba
    ``AppContext.restaurar_config_de_bodyslide``, que sin esas pruebas no toca nada.
    """
    card = "width:520px; max-width:92vw; padding:22px 24px; color:#e8e2d4;"
    with (
        _dialogo_fuera_de_paneles(TEXTO_DEL_BOTON) as dialog,
        ui.element("div").classes(_TARJETA_MODAL).style(card),
    ):
        ui.html(
            "<div style=\"font-family:'Cinzel',serif; font-weight:700; font-size:15px; letter-spacing:.1em; color:#f1e6cf; margin-bottom:6px;\">VOLVER A LA CONFIGURACIÓN ANTERIOR</div>"
            "<div style=\"font-family:'EB Garamond',serif; font-size:13.5px; color:#c9c0aa; line-height:1.45; margin-bottom:8px;\">"
            "BodySlide vuelve a la configuración que tenía antes de la construcción que se cortó. Lo que haya cambiado "
            "desde entonces deja de estar activo, pero no se pierde: Sky-Claw guarda una copia y te dice en qué "
            "carpeta.</div>"
            "<div style=\"font-family:'EB Garamond',serif; font-size:13.5px; color:#f0d9a8; line-height:1.45; margin-bottom:14px;\">"
            "<strong>Cerrá BodySlide y Outfit Studio antes de seguir.</strong> Si alguno está abierto, no se cambia "
            "nada.</div>"
        )
        with ui.element("div").style("display:flex; gap:11px; justify-content:flex-end;"):
            cancel = (
                ui.element("button")
                .classes("sc-btn sc-btn--ghost")
                .style("padding:9px 18px; font-size:12px; letter-spacing:.08em;")
            )
            with cancel:
                ui.html("Cancelar")
            cancel.on("click", lambda _=None: dialog.close())
            ok = (
                ui.element("button")
                .classes("sc-btn sc-btn--gold")
                .style("padding:9px 18px; font-size:12px; letter-spacing:.08em;")
            )
            with ok:
                ui.html("Guardar copia y volver")
            ok.on("click", lambda _=None: (on_restaurar(), dialog.close()))
    dialog.open()


@ui.refreshable
def _bodyslide_eleccion_panel() -> None:
    """BodySlide PR 4b2b: la elección de grupo y preset de esta pestaña, como panel descartable.

    Todo lo que muestra sale de :func:`vista_de_eleccion_bodyslide` (puro, testeado con catálogo sintético). Los nombres
    de grupos y presets los escribió un tercero (mods del perfil): se dibujan con ``ui.label``/``ui.select``/``ui.radio``,
    que los escapan, nunca como HTML. Con la barrera de contención baja solo se ofrece guardar la elección.
    """
    vista = vista_de_eleccion_bodyslide(eleccion_bodyslide_de(get_store(), current_tab_id()))
    if vista is None:
        return
    wrap = (
        "position:fixed; right:22px; top:84px; z-index:1000; width:min(480px, calc(100vw - 44px));"
        "padding:16px 12px 16px 18px; display:flex; align-items:flex-start; gap:8px; overflow-wrap:anywhere;"
    )
    card = "flex:1; min-width:0; max-height:66vh; overflow:auto; display:flex; flex-direction:column; gap:10px;"
    texto = "font-size:12.5px; line-height:1.5; color:#cfc5ad; word-break:break-word;"
    on_grupo = _BODYSLIDE_CALLBACKS.get("grupo")
    on_confirmar = _BODYSLIDE_CALLBACKS.get("confirmar")
    with ui.element("div").classes("sc-placa sc-aviso").style(wrap):
        with ui.element("div").style(card):
            ui.label("Forjar cuerpos · BodySlide").style(
                "font-family:'Cinzel',serif; font-weight:700; font-size:13px; letter-spacing:.12em; color:#e7d6ad;"
            )
            _bodyslide_traba(texto)
            _bodyslide_cuarentena(texto)
            if vista["grupos"]:
                ui.select(
                    vista["grupos"],
                    value=vista["grupo"],
                    label="Grupo",
                    on_change=lambda e: on_grupo(e.value) if on_grupo is not None and e.value else None,
                ).props("dense outlined dark").classes("sc-campo w-full")
            if vista["error"]:
                ui.label(vista["error"]).style(texto + " color:#e08a7a;")
            elif not vista["grupos"]:
                ui.label("El perfil no declara grupos de BodySlide.").style(texto)
            if vista["nota"]:
                ui.label(vista["nota"]).style(texto)
            if vista["opciones"]:
                eleccion = ui.radio(vista["opciones"], value=vista["marcado"]).props("dark")
                grupo = vista["grupo"]
                with ui.element("div").style("display:flex; gap:8px; flex-wrap:wrap;"):
                    guardar = (
                        ui.element("button").classes("sc-btn sc-btn--ghost").style("padding:8px 10px; font-size:11px;")
                    )
                    with guardar:
                        ui.html("Guardar elección")
                    guardar.on(
                        "click",
                        lambda _=None: on_confirmar(grupo, eleccion.value, False) if on_confirmar is not None else None,
                    )
                    if vista["construccion_habilitada"]:
                        forjar = (
                            ui.element("button")
                            .classes("sc-btn sc-btn--gold")
                            .style("padding:8px 10px; font-size:11px;")
                        )
                        with forjar:
                            ui.html("Guardar y forjar")
                        forjar.on(
                            "click",
                            lambda _=None: (
                                on_confirmar(grupo, eleccion.value, True) if on_confirmar is not None else None
                            ),
                        )
                    else:
                        ui.label(
                            "Construir desde Sky-Claw no está habilitado en esta versión: solo se guarda la elección."
                        ).style(texto + " font-size:11.5px; color:#a69d88;")
            _bodyslide_choques(vista, texto)
        x = ui.element("button").props('aria-label="Cerrar la elección de BodySlide"').classes("sc-dismiss")
        x.on(
            "click",
            lambda _=None: (
                limpiar_eleccion_bodyslide(get_store(), current_tab_id()),
                _bodyslide_eleccion_panel.refresh(),
            ),
        )
        with x:
            ui.html("&times;")


# ── HEADER ─────────────────────────────────────────────────────────────────────
def _atajo_modo_enterprise(on_modo: Callable[[str], Awaitable[str | None]]) -> None:
    """Cambia el color desde cualquier pantalla sin perder la búsqueda o el borrador del chat."""
    store = get_store()
    with _BloqueConTema("button").classes("sc-cambiar-modo").props('type="button"') as boton:
        dibujo = ui.html().style(_FRAGMENTO)

    def destino() -> str:
        return CLARO if modo_enterprise_vigente(store.get(CLAVE_MODO_ENTERPRISE)) == OSCURO else OSCURO

    def actualizar() -> None:
        modo = destino()
        boton.props["aria-label"] = boton.props["title"] = traducir("modo.usar." + modo)
        dibujo.content = enterprise.icono("sol" if modo == CLARO else "luna")

    async def alternar() -> None:
        if boton.props.get("disabled") or not _es_enterprise():
            return
        boton.props["disabled"] = True
        try:
            error = await on_modo(destino())
            if error is not None:
                ui.notify(error, type="negative")
        finally:
            if not boton.is_deleted:
                boton.props.pop("disabled", None)

    boton.al_cambiar(CLAVE_MODO_ENTERPRISE, actualizar)
    boton.on("click", alternar)


def _header(
    section: str,
    callbacks: dict[str, Callable],
    identity: dict[str, str] | None = None,
    initial_query: str = "",
) -> None:
    identity = identity or {}
    name = identity.get("name") or "Dovahkiin"
    role = identity.get("role") or "Maestro de la Forja"
    destino = section if any(item["key"] == section for item in _NAV) else "Dashboard"
    title = traducir("titulo." + destino)
    sub = traducir("bajada." + destino, nombre=name)
    hdr = (
        "position:sticky; top:0; z-index:20; height:74px; flex-shrink:0; display:flex; align-items:center; gap:16px; padding:0 22px;"
        "background:linear-gradient(180deg,#1a120c,#0b0e14); border-bottom:1px solid rgba(62,39,35,.9);"
        "box-shadow:0 8px 26px -14px rgba(0,0,0,.9);"
    )
    ajustes = traducir("nav.Settings")
    with ui.element("header").style(hdr):
        ui.html(
            '<div class="sc-dintel" style="position:absolute; left:0; right:0; bottom:-1px; height:1px; background:linear-gradient(90deg,transparent,rgba(200,168,106,.45),transparent);"></div>'
            f'<div class="sc-cabecera"><div class="sc-cabecera-titulo">{_e(title)}</div>'
            f'<div class="sc-cabecera-bajada">{_e(sub)}</div></div>'
        ).style(_FRAGMENTO)
        # Buscador real (A1): al presionar Enter dispara ``on_search`` — el
        # cableado en sky_claw_gui guarda el término y navega a "Mods", donde
        # ``build_mod_list`` lo consume para pre-filtrar (reusa ``_filter_mods``).
        with ui.element("div").classes("sc-cabecera-buscador"):
            ui.html(
                '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="#7a7159" stroke-width="2" stroke-linecap="round" style="position:absolute; left:14px; top:50%; transform:translateY(-50%); z-index:1; pointer-events:none;"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg>'
            )
            search = (
                ui.input(placeholder=traducir("nav.buscar_nombre"), value=initial_query)
                .classes("sc-buscador")
                .props('borderless dense dark input-style="color:#e8e2d4; font-family:EB Garamond,serif"')
                .style(
                    "width:100%; padding:0 14px 0 36px; background:rgba(62,39,35,.45);"
                    " border:1px solid rgba(200,168,106,.28); border-radius:5px;"
                    " box-shadow:inset 0 2px 6px rgba(0,0,0,.45);"
                )
            )
            search.props["aria-label"] = traducir("nav.buscar")
            on_search = _cb(callbacks, "on_search")
            if on_search:
                search.on("keydown.enter", lambda _=None: on_search((search.value or "").strip()))
        # right cluster (telemetry HUD + settings + user). The HUD is split into
        # its own @ui.refreshable so the live timer can pulse GPU/CPU without
        # re-rendering the settings button + user avatar.
        with (
            ui.element("div")
            .classes("sc-cuenta")
            .style("display:flex; align-items:center; gap:14px; margin-left:auto;")
        ):
            _hud_panel()
            _modo_local_panel()
            on_modo = _cb(callbacks, "on_modo_enterprise")
            if on_modo is not None:
                _atajo_modo_enterprise(on_modo)
            # Botón de Ajustes (A2): antes era un <button> decorativo sin handler.
            # Ahora navega a la sección "Settings" vía el callback de navegación.
            gear = (
                ui.element("button")
                .classes("sc-ajustes")
                .props(f'title="{ajustes}" aria-label="{ajustes}"')
                .style(
                    "width:40px; height:40px; display:flex; align-items:center; justify-content:center;"
                    " background:rgba(62,39,35,.4); border:1px solid rgba(200,168,106,.22); border-radius:5px; cursor:pointer;"
                )
            )
            on_navigate = _cb(callbacks, "on_navigate")
            if on_navigate:
                gear.on("click", lambda _=None: on_navigate("Settings"))
            with gear:
                ui.html(
                    '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="#c2b48f" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z"/></svg>'
                )
            # Identidad (A3): data-driven desde el estado (nombre/rol + iniciales
            # calculadas), en vez de los literales "Dovahkiin"/"DS" hardcodeados.
            ui.html(_identity_html(name, role))


# ── HERO ───────────────────────────────────────────────────────────────────────

#: Estado de la forja → (color del sello, variante de la barra). D3: la barra
#: ya no es dorada a fuego fijo — habla del estado. Fija también el color del
#: sello por estado (previamente VIGILANTE compartía el verde de ESTABLE).
_ESTADO_FORJA: dict[str, tuple[str, str]] = {
    "ESTABLE": ("#7fc08c", "estable"),
    "VIGILANTE": ("#e0a13c", "vigilante"),
    "EN DISPUTA": (RED_SOFT, "disputa"),
}


def _estado_de_forja(conflicts: int) -> tuple[str, str, str]:
    """Deriva ``(estado, color del sello, variante de barra)`` del conteo de conflictos.

    Los umbrales viven acá y no dentro del f-string del hero para que un test
    pueda enumerarlos: la barra sólo es señal si su color SALE del dato.
    """
    estado = "ESTABLE" if conflicts == 0 else ("VIGILANTE" if conflicts < 5 else "EN DISPUTA")
    color, variante = _ESTADO_FORJA[estado]
    return estado, color, variante


#: Cuánto fuego enciende la salud por sí sola; con algo corriendo arde entero (``_FUEGO_TRABAJANDO``).
_FUEGO_POR_SALUD: dict[str, int] = {"estable": 0, "vigilante": 1, "disputa": 2}
_FUEGO_TRABAJANDO = 3

#: Las tres cortinas de llama, de atrás para adelante: ``(duración, adelanto)`` en segundos.
_LLAMAS: tuple[tuple[float, float], ...] = ((2.3, 0.4), (1.7, 1.1), (1.1, 0.2))

#: Chispas de la punta: ``(ángulo, escala, largo en px, duración, adelanto, fuego desde el que saltan)``.
_CHISPAS: tuple[tuple[int, float, int, float, float, int], ...] = (
    (-58, 0.46, 9, 1.5, 0.3, 1),
    (24, 0.62, 8, 1.8, 0.65, 1),
    (-22, 0.78, 10, 2.1, 1.2, 1),
    (52, 0.5, 8, 1.6, 1.5, 2),
    (-38, 0.66, 9, 1.9, 0.9, 2),
    (8, 0.9, 10, 2.3, 1.8, 3),
    (38, 0.7, 9, 1.7, 0.45, 3),
    (-70, 0.4, 7, 1.4, 1.1, 3),
    (66, 0.42, 7, 1.5, 1.35, 3),
    (-8, 0.84, 9, 2.0, 0.8, 3),
)


def _integridad_html(
    conflicts: int, trabajo: str | None = None, *, empresa: bool = False, con_mods: bool = True
) -> str:
    """Cartel «ESTADO DE LA FORJA» del hero: sello, barra sobre el fuego y cifras (D3).

    Seam puro (sin llamadas a ``ui.*``, completamente testeable de forma aislada),
    igual que :func:`_vitals_html` y :func:`_hud_html`. Dos ejes que no se pisan: el
    COLOR dice la salud —entero en ``.sc-bar--<variante>`` de styles.css, sin fondo
    inline, para que el ancla lo verifique sobre el HTML real— y el FUEGO dice la
    actividad. ``trabajo`` es lo que devuelve :func:`_trabajo_en_la_fragua`.
    """
    integrity = max(60, 100 - conflicts * 5)
    estado, estado_color, bar_variant = _estado_de_forja(conflicts)
    if empresa:
        actividad = ""
        if trabajo is not None:
            actividad = f"<span>En curso{': ' + _e(trabajo) if trabajo else ''}</span>"
        if not con_mods and conflicts == 0:
            return f'<div class="sc-salud" data-estado="vacio" role="status"><span>Sin mods activos</span>{actividad}</div>'
        return (
            f'<div class="sc-salud" data-estado="{bar_variant}" role="status" title="Estimación según los conflictos registrados">'
            f"<span>{_e(estado)}</span><span>Integridad <b>{integrity}%</b></span>"
            f'<meter aria-label="Integridad" min="0" max="100" value="{integrity}"></meter>{actividad}</div>'
        )
    fuego = _FUEGO_POR_SALUD[bar_variant]
    trabajando = tarea = ""
    if trabajo is not None:
        fuego = _FUEGO_TRABAJANDO
        trabajando = " sc-fragua--trabajando"
        nombre = f"<b>En la fragua:</b> {_e(trabajo)}" if trabajo else "<b>En la fragua</b>"
        tarea = f'<span class="sc-fragua-tarea">{nombre}</span>'
    llamas = chispas = ""
    if fuego:
        cortinas = "".join(
            f'<i class="sc-deco" style="animation:scPulse {dura}s ease-in-out -{adelanto}s infinite;"></i>'
            for dura, adelanto in _LLAMAS
        )
        llamas = f'<span class="sc-fuego">{cortinas}</span>'
        # El recorrido lo pone scEmber; el ángulo y la escala van en propiedades aparte, que se le suman.
        trazos = "".join(
            f'<b class="sc-ember" style="animation:scEmber {dura}s cubic-bezier(.15,.6,.4,1) -{adelanto}s infinite;'
            f' rotate:{angulo}deg; scale:{escala}; width:{2 / escala:.1f}px; height:{largo / escala:.0f}px;"></b>'
            for angulo, escala, largo, dura, adelanto, desde in _CHISPAS
            if fuego >= desde
        )
        chispas = f'<span class="sc-chispas">{trazos}</span>'
    # La ola de calor avanza en pasos finos: mover un fondo repinta la barra, y 20 veces por segundo alcanzan.
    return (
        f'<div class="sc-fragua sc-fragua--{bar_variant}{trabajando}" style="--sc-fraccion:{integrity / 100};">'
        '<div class="sc-fragua-cab"><span class="sc-fragua-titulo">ESTADO DE LA FORJA</span>'
        f'<span class="sc-fragua-sello" style="color:{estado_color};">◆ {_e(estado)}</span></div>'
        f'<div class="sc-hogar" aria-hidden="true"><span class="sc-fulgor"></span>{llamas}<span class="sc-brasas"></span>'
        '<div class="sc-hierro"><div class="sc-hierro-riel">'
        f'<div class="sc-hierro-tramo sc-deco sc-bar--{bar_variant}" style="animation:scShimmer 3.5s steps(70) infinite;"></div>'
        f'</div><span class="sc-hierro-punta"></span></div>{chispas}</div>'
        f'<div class="sc-fragua-cifras"><span>Integridad {integrity}%</span>{tarea}<span>{_e(conflicts)} conflictos</span></div></div>'
    )


def _trabajo_en_la_fragua(en_curso: dict[str, str] | None) -> str | None:
    """Qué dice el cartel de lo que corre: ``None`` si no corre nada; si corre, el nombre de la herramienta.

    El turno único también lo toman el cierre de la app y el orden de carga, que no son rituales: ahí
    devuelve ``""`` y el cartel arde sin inventarles un nombre.
    """
    if en_curso is None:
        return None
    if en_curso.get("tool_key") == "grass_cache":
        return "Caché de pasto"
    return next((r["tech"] for r in _RITUALS if r["tool"] == en_curso.get("tool_key")), "")


@ui.refreshable
def _fragua_panel(conflicts: int, *, con_mods: bool = True) -> None:
    """El cartel, con refresco propio: la forja se enciende y se apaga sin reconstruir la página."""
    trabajo = _trabajo_en_la_fragua(ritual_en_curso(get_store()))
    ui.html(_integridad_html(conflicts, trabajo, empresa=_es_enterprise(), con_mods=con_mods)).style(_FRAGMENTO)


def _hero(active: int, conflicts: int, callbacks: dict[str, Callable]) -> None:
    ascuas = "".join(
        f'<span class="sc-ember sc-hero-ascua" style="left:{x}%; bottom:{y}px; animation:scEmber {dura}s linear {demora}s infinite;"></span>'
        for x, y, dura, demora in (
            (64, 30, 6.5, 0.2),
            (72, 20, 7.8, 1.4),
            (80, 40, 5.6, 2.6),
            (58, 18, 8.4, 3.3),
            (88, 26, 7.0, 4.1),
        )
    )
    with ui.element("section").classes("sc-hero"):
        empresa = _es_enterprise()
        if empresa:
            ui.html(enterprise.PAISAJE).classes("sc-paisaje")
        else:
            ui.html(
                '<div class="sc-hero-fondo" aria-hidden="true"></div><div class="sc-hero-vivo" aria-hidden="true">'
                f'<div class="sc-deco sc-hero-aurora" style="animation:scAurora 13s ease-in-out infinite;"></div>{ascuas}</div>'
            ).style(_FRAGMENTO)
        with ui.element("div").classes("sc-hero-texto"):
            if empresa:
                ui.html(f"<h1>{_e(traducir('nav.panel'))}</h1>")
            else:
                ui.html(
                    '<div class="sc-hero-cejilla" aria-hidden="true">ᛞᚱᚪᚷᚩᚾᛒᚩᚱᚾ</div>'
                    "<h1>SALVE, DOVAHKIIN</h1>"
                    f"<p>Tu forja está despierta. <b>{_e(active)} mods</b> montan guardia sobre Tamriel y el orden de carga aguarda tu palabra.</p>"
                )
            with ui.element("div").classes("sc-hero-acciones"):
                _fragua_panel(conflicts, con_mods=active > 0)
                prepare = _cb(callbacks, "on_cta_primary")
                # La silueta de hoja, el filo y el halo los pone el contenedor .sc-cta-forja
                # (styles.css §16): un clip-path recorta el box-shadow del propio botón.
                with ui.element("div").classes("sc-cta-forja"):
                    btn = (
                        ui.element("button")
                        .classes("sc-btn sc-btn--gold")
                        .style(
                            "display:flex; align-items:center; gap:11px; padding:15px 44px;"
                            "font-size:15px; letter-spacing:.12em;"
                            # La transición inline extiende la de .sc-btn: sin "filter" acá,
                            # el brightness del hover cambiaba sin transición.
                            "transition:filter .2s ease, transform .2s;"
                        )
                    )
                    if prepare:
                        btn.on("click", lambda _=None: prepare())
                    with btn:
                        texto = (
                            f"Gestionar mods {enterprise.icono('ir')}"
                            if empresa
                            else f"{emblema_html('martillo', 25)} PREPARAR JUEGO"
                        )
                        ui.html(texto).style(_FRAGMENTO)


# ── STAT PLAQUES ───────────────────────────────────────────────────────────────
def _stats(active: int, pending: int, conflicts: int, storage: float) -> None:
    # No fabricated trend badges ("↑ 5%", "nuevo", "↓ 2"): there's no historical
    # series to compute deltas from, so the plaques show only the real current
    # value plus a static descriptor.
    valores = {"mods": str(active), "pending": str(pending), "conflicts": str(conflicts), "space": f"{storage:.1f}"}
    empresa = _es_enterprise()
    tarjetas = "".join(
        f'<div class="sc-card sc-placa sc-kpi" data-indicador="{kpi["emblema"]}" style="--sc-tono:{kpi["tone"]};"><div>'
        f'<div class="sc-kpi-rotulo">{_e(kpi["titulo"] if empresa else kpi["label"])}</div>'
        f'<div class="sc-kpi-cifra">{_e(valores[kpi["emblema"]])}<small>{_e(kpi["unit"])}</small></div>'
        f'<div class="sc-kpi-bajada">{_e(kpi["sub"])}</div></div>'
        f'<span class="sc-insignia" aria-hidden="true">{enterprise.icono(kpi["emblema"]) if empresa else emblema_html(kpi["emblema"], 54)}</span></div>'
        for kpi in _KPIS
    )
    ui.html(f'<div class="sc-kpis">{tarjetas}</div>')


# ── RITUALES DE LA FORJA ───────────────────────────────────────────────────────
#: Insignias OPERATIVAS de una tarjeta (lo que está pasando ahora), aparte del
#: estado de instalación de ``_RITUAL_STATE_STYLE``. Congeladas por igualdad en
#: test_ritual_en_curso.py. El texto es la señal; el color sólo la matiza.
_INSIGNIAS_OPERATIVAS: dict[str, dict[str, str]] = {
    "ejecutando": {"texto": "EJECUTANDO…", "color": "#ffc27a"},
    "instalando": {"texto": "INSTALANDO…", "color": "#ffc27a"},
    "accion": {"texto": "ACCIÓN REQUERIDA", "color": "#e0a13c"},
}


def _estado_operativo_de_tarjeta(
    tool_key: str, en_curso: dict[str, str] | None, accion: dict[str, Any] | None
) -> dict[str, Any]:
    """Seam puro: qué muestra UNA tarjeta dado lo que corre y la acción pendiente.

    * ``bloqueada``: hay un single-flight tomado (por cualquier tool) — ningún
      botón de la grilla puede lanzar otro.
    * ``insignia``: la fase, sólo en la tarjeta de la tool que corre; si no,
      «acción requerida» cuando la acción de resume es de ESTA tool.
    * ``accion``: la acción de resume, sólo en la tarjeta de su tool.
    """
    propia = accion if accion is not None and accion.get("tool_key") == tool_key else None
    insignia: str | None = None
    if en_curso is not None and en_curso.get("tool_key") == tool_key and en_curso.get("fase") in _INSIGNIAS_OPERATIVAS:
        insignia = en_curso["fase"]
    elif propia is not None:
        insignia = "accion"
    return {"insignia": insignia, "bloqueada": en_curso is not None, "accion": propia}


#: Lo que sólo tiene sentido en el Panel de una copia de WB315, en el orden en que se usa.
_ACCIONES_DE_LA_COPIA_WB315 = (
    ("on_abrir_mo2_wb315", "Abrir MO2 de esta copia"),
    ("on_comprobar_wb315", "Comprobar parche y entrada a Synthesis"),
)


@ui.refreshable
def _rituales(callbacks: dict[str, Callable]) -> None:
    if _es_enterprise():
        ui.html(f"<h2>Herramientas</h2><span>{len(_RITUALS)}</span>").classes("sc-panel-cab")
    else:
        ui.html(
            '<div style="display:flex; align-items:center; gap:16px; margin-bottom:6px;">'
            "<h2 style=\"margin:0; font-family:'Cinzel',serif; font-weight:700; font-size:17px; letter-spacing:.2em; color:#e7d6ad;\">RITUALES DE LA FORJA</h2>"
            f"{divisor_linea_html('rgba(200,168,106,.4)')}</div>"
            f"<p style=\"margin:0 0 18px; font-family:'EB Garamond',serif; font-style:italic; font-size:14px; color:#a69d88;\">El Motor Invisible — {len(_RITUALS)} herramientas legendarias, un solo gesto.</p>"
        )
    snapshot = get_store().get(STORE_KEY_ENV)
    on_ritual_run = _cb(callbacks, "on_ritual_run")
    on_ritual_install = _cb(callbacks, "on_ritual_install")
    # Refreshable propio: el estado «en curso» y la acción de resume cambian sin
    # re-renderizar la página (que resetearía el input del chat).
    en_curso = ritual_en_curso(get_store())
    accion = resolve_ritual_resume_action(get_store(), current_tab_id())
    de_la_copia = [(callbacks[clave], texto) for clave, texto in _ACCIONES_DE_LA_COPIA_WB315 if callbacks.get(clave)]
    if de_la_copia and get_store().get(STORE_KEY_LECTOR_WB315) is True:
        with ui.element("div").style("display:flex; flex-wrap:wrap; gap:12px; margin-bottom:16px;"):
            for al_tocar, texto in de_la_copia:
                boton = ui.element("button").classes("sc-btn sc-btn--ghost").style("padding:9px 14px; font-size:12px;")
                with boton:
                    ui.label(texto)
                if en_curso is not None:
                    boton.props("disabled")
                else:
                    boton.on("click", al_tocar)
    asistente = _cb(callbacks, "on_asistente_wb315")
    if asistente is not None:
        trabajando = en_curso is not None and en_curso.get("tool_key") == "asistente_wb315"
        entrada_asistente_wb315(asistente, _dialogo_fuera_de_paneles, trabajando=trabajando)
    _etapa9_estado_panel()
    modo = modo_de_interaccion_del_cliente()
    guia: dict[str, Any] | None = None
    with ui.element("div").classes("sc-rituales"):
        for r in _RITUALS:
            lectura = get_store().get(STORE_KEY_LECTOR_WB315)
            estado = _ritual_status(snapshot, r["tool"], lectura=lectura)
            if r["tool"] == "wrye_bash" and lectura is not None:
                r = {
                    **r,
                    "desc": (
                        "Combina listas niveladas en una salida privada. El parche queda inactivo."
                        if lectura is True
                        else "Revisá la versión y los archivos del auxiliar de listas de WB315."
                    ),
                }
            # H-12 y #997: el modo de la etapa 9 y «Antes de arrancar» sólo si el botón va a despachar de verdad.
            con_guia = r["tool"] in RITUALES_CON_MODO_DE_INTERACCION and _ritual_action(r["tool"], estado) == "run"
            if con_guia:
                guia = vista_de_checklist(get_store().get(STORE_KEY_CHECKLIST_ETAPA9), modo=modo)
            _ritual_card(
                r,
                estado,
                on_ritual_run,
                on_ritual_install,
                _estado_operativo_de_tarjeta(r["tool"], en_curso, accion),
                guia if con_guia else None,
            )
    if guia is not None:
        # La misma vista que recibió la tarjeta: si el botón se frena, la guía dice por qué.
        crear_guia_antes_de_arrancar(
            guia,
            ayuda_del_modo=_AYUDA_DEL_MODO[modo],
            on_revisar=_ETAPA9_CALLBACKS.get("revisar"),
            on_usar_asistido=_usar_asistido,
        )


# Per-state chrome for a ritual card. "unknown" = scan hasn't landed yet, so we
# stay honest (neutral, no Ejecutar/Instalar claim) until the snapshot arrives.
# La atenuación de los estados no-listos va SOLO a lo decorativo (``deco_opacity``
# sobre el medallón y ``metal``, la clase que enfría la placa) — nunca a la
# tarjeta entera: un ``opacity`` global también bajaba el contraste del texto
# (#8a8270 componía ~2.5:1 con opacity .62, bajo WCAG AA; revisión Codex #522).
_RITUAL_STATE_STYLE: dict[str, dict[str, str]] = {
    "available": {
        "deco_opacity": "1",
        "metal": "",
        "label": "Disponible",
        "color": "#9bbf8e",
        "btn_label": "Ejecutar",
        "btn_style": "color:#d8c69a; border-color:rgba(156,122,64,.5);",
    },
    "present_unverified": {
        "deco_opacity": "1",
        "metal": "",
        "label": "Presente, sin verificar",
        "color": "#d9b078",
        "btn_label": "Verificar",
        "btn_style": "color:#ffb05a; border-color:rgba(200,140,20,.5);",
    },
    "missing": {
        "deco_opacity": "1",
        "metal": "sc-ritual--frio",
        "label": "No instalado",
        "color": "#b8946a",
        "btn_label": "Instalar",
        "btn_style": "color:#ffb05a; border-color:rgba(200,100,20,.5);",
    },
    "unknown": {
        "deco_opacity": ".8",
        "metal": "",
        "label": "Verificando…",
        "color": "#a39a85",
        "btn_label": "Ejecutar",
        "btn_style": "color:#a39a85; border-color:rgba(120,120,120,.4);",
    },
}


def _ritual_card(
    r: dict[str, str],
    state: str = "unknown",
    on_ritual_run: Callable | None = None,
    on_ritual_install: Callable | None = None,
    operativo: dict[str, Any] | None = None,
    guia: dict[str, Any] | None = None,
) -> None:
    """Una tarjeta de la grilla.

    ``guia`` es la vista de «Antes de arrancar»: sólo la recibe la tarjeta que despacha con modo de
    interacción. Con ella se ofrece el selector de modo y, si hay un bloqueante, se frena el botón.
    """
    operativo = operativo or {"insignia": None, "bloqueada": False, "accion": None}
    insignia = _INSIGNIAS_OPERATIVAS.get(operativo["insignia"] or "")
    corriendo = operativo["insignia"] in (FASE_EJECUTANDO, FASE_INSTALANDO)
    bloqueada = bool(operativo["bloqueada"])
    accion_resume = operativo["accion"]
    style = _RITUAL_STATE_STYLE.get(state, _RITUAL_STATE_STYLE["unknown"])
    btn_label = style["btn_label"]
    btn_style = style["btn_style"]
    action = _ritual_action(r["tool"], state)
    empresa = _es_enterprise()
    # Un tool detectado que Sky-Claw no ejecuta (SKSE) está instalado y listo, pero no
    # hay nada que "ejecutar": el label genérico del estado mentiría.
    if action == "installed":
        btn_label = "Instalado"
        # El botón queda como indicador, no como acción: sin esto el cursor prometía
        # un click que no lleva a ninguna parte.
        btn_style += " cursor:default;"
    frenada_por_la_guia = False
    if guia is not None and not guia["puede_arrancar"]:
        # #997: con un bloqueante el botón no despacha: la corrida iba a cortar igual.
        frenada_por_la_guia = True
        btn_label = _e(guia["boton"])
    # Un solo tono tiñe canto, medallón y emblema. Frío y al rojo traen el suyo en styles.css §18: el
    # inline le ganaría a la clase, así que el tono propio viaja sólo cuando ninguna de las dos manda.
    metal = "sc-ritual--al-rojo" if corriendo else style["metal"]
    tarjeta = ui.element("div").classes(f"sc-card sc-placa sc-ritual {metal}")
    if not metal:
        tarjeta.style(f"--sc-tono:{r['tone']};")
    tarjeta.props["data-estado"] = operativo["insignia"] if insignia else state
    tarjeta.props["data-accion"] = action
    tecnica = f'<span class="sc-ritual-tecnica">{_e(r["tech"])}</span>'
    titulo = f'<div class="sc-ritual-titulo">{_e(r["label"])}</div>'
    if empresa:
        cabecera = f'{enterprise.icono(r["tool"])}<div class="sc-ritual-cab">{titulo}{tecnica}</div>'
    else:
        simbolo = medallon_html(r["tool"], "1" if corriendo else style["deco_opacity"])
        cabecera = f'<div class="sc-ritual-cab">{simbolo}{tecnica}</div>{titulo}'
    with tarjeta:
        ui.html(f'{cabecera}<div class="sc-ritual-bajada">{_e(r["desc"])}</div>').style(_FRAGMENTO)
        if accion_resume is not None and _resume_disponible():
            # Control obligatorio del flujo (Fase 2 de Wrye Bash / handoff de
            # DynDOLOD) en un lugar que no se descarta: mismo despachador que el toast.
            with ui.element("div").classes("sc-ritual-extra"):
                fase2 = ui.element("button").classes("sc-btn sc-btn--gold").style("padding:8px 10px; font-size:11px;")
                if bloqueada:
                    fase2.props("disabled")
                fase2.on("click", lambda _=None, a=accion_resume: _despachar_resume(a))
                with fase2:
                    ui.html(_e(str(accion_resume.get("label", "Continuar"))))
                detalle_resume = str(accion_resume.get("detail", "") or "")
                if detalle_resume:
                    ui.html(
                        f"<div style=\"font-family:'Spline Sans Mono',monospace; font-size:10px; line-height:1.4; color:#a69d88; word-break:break-word;\">{_e(detalle_resume)}</div>"
                    )
        if guia is not None:
            with ui.element("div").classes("sc-ritual-extra"):
                _selector_de_modo_de_interaccion()
        with ui.element("div").classes("sc-ritual-pie"):
            if insignia is not None:
                # El pulso es decoración (.sc-deco → se apaga con reduced-motion); el
                # estado lo dice el TEXTO de la insignia, que toma el lugar del de instalación.
                ui.html(
                    f'<div class="sc-ritual-estado" style="color:{insignia["color"]};">'
                    '<span class="sc-deco" style="animation:scPulse 1.6s ease-in-out infinite;" aria-hidden="true"></span>'
                    f"<span>{insignia['texto']}</span></div>"
                )
            else:
                ui.html(
                    f'<div class="sc-ritual-estado" style="color:{style["color"]};">'
                    f'<span aria-hidden="true"></span><span>{style["label"]}</span></div>'
                )
            b = (
                ui.element("button")
                .classes("sc-ritual-btn")
                .style(
                    f"padding:6px 12px; cursor:pointer; font-family:'Cinzel',serif; font-size:11.5px; font-weight:600;"
                    f"letter-spacing:.1em; background:rgba(0,0,0,.3); border:1px solid; border-radius:4px; {btn_style}"
                    f"{filo_de_boton(btn_style)}"
                )
            )
        if bloqueada or frenada_por_la_guia:
            # Hay un single-flight tomado: un segundo click sólo devolvería el aviso
            # «ya hay un ritual en curso». El botón lo dice sin tener que apretarlo.
            # #997: lo mismo con un bloqueante del checklist: el rótulo ya dice qué arreglar.
            b.props("disabled")
        # Fase 2: an available tool runs for real through the supervisor dispatcher
        # (HITL-gated). Follow-up C: a "missing" tool with an auto-installer downloads
        # it through ToolsInstaller (download approval parks the GUI modal). Tools with
        # no installer (Wrye Bash / DynDOLOD) keep the honest interim notice.
        if action == "elegir":
            btn_label = "Elegir y forjar"
            on_abrir = _BODYSLIDE_CALLBACKS.get("abrir")
            if on_abrir is not None:
                b.on("click", lambda _=None: on_abrir())
        elif action == "run" and on_ritual_run is not None:
            b.on("click", lambda _=None, tool=r["tool"]: on_ritual_run(tool))
        elif action == "install" and on_ritual_install is not None:
            b.on("click", lambda _=None, tool=r["tool"]: on_ritual_install(tool))
        elif action == "verify" and on_ritual_install is not None:
            # Mismo seam que "Instalar": `ensure_skse` decide entre verificar (caso
            # idempotente → PRESENT_BUT_UNVERIFIED publicado como warning, sin HITL/
            # egress/writes) o instalar de verdad. La tarjeta no promete resultado.
            b.on("click", lambda _=None, tool=r["tool"]: on_ritual_install(tool))
        elif action == "installed":
            # Rama propia, y no el aviso interino de abajo: ese le diría "disponible en
            # la próxima iteración" a un componente que YA está instalado.
            b.on(
                "click",
                lambda _=None, lbl=r["label"], tech=r["tech"]: ui.notify(
                    f"{lbl} ({tech}) ya está instalado: lo carga el juego, no hay nada que ejecutar.",
                    type="positive",
                ),
            )
        elif empresa and action == "none":
            # La acción sigue siendo informativa. El texto no ofrece ejecutar ni instalar algo sin soporte.
            btn_label = "Ver motivo"
            motivo = (
                "El escaneo todavía no confirmó si la herramienta está instalada."
                if state == "unknown"
                else f"Sky-Claw no tiene un instalador automático para {r['tech']}."
            )
            b.on("click", lambda _=None: ui.notify(motivo, type="info"))
        else:
            b.on(
                "click",
                lambda _=None, lbl=r["label"], tech=r["tech"]: ui.notify(
                    f"{lbl} ({tech}): disponible en la próxima iteración.", type="info"
                ),
            )
        with b:
            ui.html(btn_label)
        b.props["aria-label"] = f"{btn_label} · {r['tech']}"


# ── ORDEN DE CARGA ─────────────────────────────────────────────────────────────
def _orden_carga(mods: list[dict[str, Any]], callbacks: dict[str, Callable]) -> None:
    titulo = "Orden de carga" if _es_enterprise() else "ORDEN DE CARGA"
    with ui.element("section").classes("sc-placa sc-panel"):
        with ui.element("div").classes("sc-panel-cab"):
            ui.html(
                f"<h2 style=\"margin:0; font-family:'Cinzel',serif; font-weight:700; font-size:15px; letter-spacing:.14em; color:#ecdfc2;\">{titulo}</h2>"
                f"<span style=\"font-family:'Spline Sans Mono',monospace; font-size:11px; color:#e6c98c; padding:2px 9px; border:1px solid rgba(200,168,106,.6); border-radius:99px; background:rgba(200,168,106,.12);\">{_e(len(mods))}</span>"
                '<span style="flex:1;"></span>'
            ).style(_FRAGMENTO)
            view_all = _cb(callbacks, "on_view_all_mods")
            vb = ui.element("button").style(
                "font-family:'Cinzel',serif; font-size:12px; letter-spacing:.08em; color:#ecd9a8; background:none; border:none; cursor:pointer; text-decoration:underline; text-underline-offset:3px;"
            )
            with vb:
                ui.html("Ver todo" if _es_enterprise() else "Ver Todo")
            if view_all:
                vb.on("click", lambda _=None: view_all())
        with (
            ui.element("div")
            .classes("sc-scroll")
            .style("max-height:392px; overflow-y:auto; overflow-x:hidden; padding:6px 10px;")
        ):
            on_mod = _cb(callbacks, "on_mod_click")
            if not mods:
                # Rig MVP 2026-12-07 (P15a): sin datos no se inventan mods; se dice que todavía no hay.
                ui.html(
                    "<div style=\"padding:18px 10px; font-family:'EB Garamond',serif; font-size:14px; color:#a99f88;\">"
                    "Todavía no hay mods registrados. Aparecen cuando Sky-Claw lee la instancia de MO2.</div>"
                ).style(_FRAGMENTO)
            for idx, m in enumerate(mods[:30], 1):
                _mod_row(idx, m, on_mod)


def _mod_row(idx: int, m: dict[str, Any], on_mod: Callable | None) -> None:
    status = _derive_status(m)
    name = str(m.get("name", "Mod desconocido"))
    size_mb = float(m.get("size_mb", 0) or 0)
    size = f"{size_mb / 1024:.1f} GB" if size_mb > 1024 else f"{size_mb:.0f} MB"
    ver = str(m.get("version", "") or "—")
    dot, status_label, name_color = {
        "active": (GREEN, "Activo", "#d9cfb6"),
        "update": ("#e0b341", "Update", "#e7d6ad"),
        "conflict": (RED, "Conflicto", "#e7d6ad"),
        "inactive": ("#a39a85", "Inactivo", "#a39a85"),
    }.get(status, (GREEN, "Activo", "#d9cfb6"))
    is_conflict = status == "conflict"
    conflict_badge = (
        "<span style=\"font-family:'Cinzel',serif; font-size:9.5px; letter-spacing:.08em; color:#e88a82; padding:1px 7px; border:1px solid rgba(197,82,74,.6); border-radius:99px; background:rgba(197,82,74,.14); flex-shrink:0;\">CONFLICTO</span>"
        if is_conflict
        else ""
    )
    row = (
        ui.element("div")
        .classes("sc-row")
        .style(
            "display:flex; align-items:center; gap:13px; padding:11px 12px; border-radius:4px; border-bottom:1px solid rgba(200,168,106,.07); cursor:pointer;"
        )
    )
    row.props["data-estado"] = status
    if on_mod:
        row.props("role=button tabindex=0")
        row.props["title"] = name
        for evento in ("click", "keydown.enter.prevent", "keydown.space.prevent"):
            row.on(evento, lambda _=None, n=name: on_mod(n))
    with row:
        ui.html(
            f"<span style=\"font-family:'Spline Sans Mono',monospace; font-size:11px; color:#a69d88; width:18px; flex-shrink:0;\">{idx}</span>"
            f'<span style="width:9px; height:9px; flex-shrink:0; border-radius:50%; background:{dot}; box-shadow:0 0 7px {dot};"></span>'
            '<div style="flex:1; min-width:0;"><div style="display:flex; align-items:center; gap:9px;">'
            f"<span style=\"font-family:'Cinzel',serif; font-size:14px; color:{name_color}; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;\">{_e(name)}</span>{conflict_badge}</div>"
            f"<div style=\"font-family:'Spline Sans Mono',monospace; font-size:10.5px; color:#9a917d; margin-top:2px;\">{_e(ver)} · {_e(size)}</div></div>"
            f"<span style=\"font-family:'EB Garamond',serif; font-style:italic; font-size:12px; color:{dot}; width:74px; text-align:right; flex-shrink:0;\">{status_label}</span>"
        ).style(_FRAGMENTO)


# ── ASISTENTE ARCANO ───────────────────────────────────────────────────────────
@ui.refreshable
def _asistente_panel(callbacks: dict[str, Callable]) -> None:
    """Chat con refreshable propio (P20): un mensaje nuevo no reconstruye la página ni mueve su scroll."""
    leer = _CHAT_FUENTE.get("leer")
    mensajes, pensando = leer() if leer is not None else ([], False)
    _asistente(mensajes, pensando, callbacks)
    # La lista de mensajes se recrea en cada refresco: se la deja mostrando lo último.
    ui.run_javascript(
        "requestAnimationFrame(() => { const e = document.getElementById('sc-chat-mensajes');"
        " if (e) e.scrollTop = e.scrollHeight; window.skyClawVoz?.actualizar(); });"
    )


def _asistente(chat_messages: list[dict[str, Any]], is_thinking: bool, callbacks: dict[str, Callable]) -> None:
    with _BloqueConTema("section").classes("sc-placa sc-panel sc-panel--frio") as asistente:
        with ui.element("div").classes("sc-panel-cab"):
            cabecera = ui.html().style(_FRAGMENTO)
            on_new_chat = _cb(callbacks, "on_new_chat")
            nueva = (
                ui.element("button")
                .classes("sc-btn sc-btn--ghost")
                .style("margin-left:auto; padding:7px 12px; font-size:11px; white-space:nowrap;")
            )
            # Con una respuesta en camino queda deshabilitado: aparecería suelta en la charla nueva.
            if is_thinking or on_new_chat is None:
                nueva.props('disabled title="Esperá a que termine la respuesta"')
            else:
                nueva.props('title="Borra esta charla y empieza de cero. No toca tus mods."')
                nueva.on("click", lambda _=None: on_new_chat())
            with nueva:
                ui.html("Nueva charla")
        # Messages
        with (
            ui.element("div")
            .classes("sc-scroll")
            .props('id="sc-chat-mensajes"')
            .style(
                "position:relative; flex:1; min-height:212px; max-height:420px; overflow-y:auto; padding:16px 18px; display:flex; flex-direction:column; gap:13px;"
            )
        ):
            bienvenida = ui.html() if not chat_messages else None
            for c in chat_messages:
                ui.html(_burbuja_html(str(c.get("content", "")), is_user=bool(c.get("is_user", False))))
            if is_thinking:
                ui.html(
                    '<div class="sc-chat-espera" style="display:flex; align-items:center; gap:8px; font-family:\'EB Garamond\',serif; font-style:italic; font-size:13px;">'
                    '<span style="display:inline-flex; gap:3px;">'
                    '<span class="sc-deco" style="width:5px; height:5px; border-radius:50%; background:#c8a86a; animation:scBlink 1.2s infinite;"></span>'
                    '<span class="sc-deco" style="width:5px; height:5px; border-radius:50%; background:#c8a86a; animation:scBlink 1.2s .2s infinite;"></span>'
                    '<span class="sc-deco" style="width:5px; height:5px; border-radius:50%; background:#c8a86a; animation:scBlink 1.2s .4s infinite;"></span></span>'
                    "Consultando los pergaminos…</div>"
                )
        controles_de_voz()
        # Input row
        with ui.element("div").style("position:relative; display:flex; gap:9px; padding:0 16px 13px;"):
            on_send = _cb(callbacks, "on_send_message")
            # Un mensaje entrante reconstruye este panel. El borrador es efímero y de esta ventana.
            sesion = app.storage.client
            chat_input = (
                ui.input(placeholder="Habla, y escucharé…", value=sesion.get(BORRADOR, ""))
                .bind_value_to(sesion, BORRADOR)
                .classes("sc-chat-input")
                .props(
                    'dense borderless dark aria-label="Mensaje al asistente" input-style="color:#e8e2d4; font-family:EB Garamond,serif; font-size:14.5px"'
                )
                .style(
                    "flex:1; min-width:0; padding:4px 13px;"
                    "background:rgba(0,0,0,.34); border:1px solid rgba(200,168,106,.26); border-radius:5px;"
                    "box-shadow:inset 0 2px 6px rgba(0,0,0,.45);"
                )
            )

            def _send(_=None) -> None:
                # Preserve the optimistic-clear + rollback contract from
                # create_chat_preview: on a daemon/network failure the text is
                # restored and the user is notified, not silently erased (Codex #208).
                from .sections.chat_preview import _try_send_with_rollback

                original = chat_input.value or ""
                msg = original.strip()
                if not msg or not on_send:
                    return
                chat_input.value = ""
                _try_send_with_rollback(
                    msg,
                    on_send=on_send,
                    restore_fn=lambda text: setattr(chat_input, "value", text),
                    notify_fn=lambda text: ui.notify(text, type="negative"),
                    original_text=original,
                )

            chat_input.on("keydown.enter", _send)
            sb = ui.element("button").style(
                "width:44px; flex-shrink:0; display:flex; align-items:center; justify-content:center; cursor:pointer;"
                "background:linear-gradient(180deg,#f3dca0,#c8a86a 58%,#9c7a40); border:1px solid #f6e6bd; border-radius:5px; box-shadow:inset 0 1px 0 rgba(255,255,255,.12);"
            )
            sb.props('type="button" aria-label="Enviar mensaje"')
            sb.on("click", _send)
            with sb:
                ui.html(
                    '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="#1c130a" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>'
                )

    indicacion_forja = chat_input.props["placeholder"]

    def actualizar() -> None:
        empresa = _es_enterprise()
        cabecera.content = (
            f"{enterprise.icono('asistente')}<h2>Asistente</h2>"
            if empresa
            else f'<span class="sc-ranura" aria-hidden="true">{emblema_html("cuervo", 41)}</span>'
            "<div><div style=\"font-family:'Cinzel',serif; font-weight:700; font-size:15px; letter-spacing:.06em; color:#ecdfc2;\">Asistente Arcano</div>"
            "<div style=\"font-family:'EB Garamond',serif; font-style:italic; font-size:12.5px; color:#a69d88;\">Consejero de la forja</div></div>"
        )
        chat_input.props["placeholder"] = "Escribí un mensaje…" if empresa else indicacion_forja
        if bienvenida is not None:
            saludo = (
                "¿Qué querés revisar de tu instalación?"
                if empresa
                else "¡Salve, Dovahkiin! Soy tu Asistente Arcano. ¿Qué deseas forjar hoy?"
            )
            bienvenida.content = _burbuja_html(saludo, is_user=False)

    asistente.al_cambiar(CLAVE_TEMA, actualizar)


def _burbuja_html(text: str, is_user: bool) -> str:
    if is_user:
        wrap = "display:flex; justify-content:flex-end;"
        who, who_color, who_align = "TÚ", "#a39a85", "text-align:right;"
        bubble = (
            "background:rgba(200,168,106,.14); color:#f1e6cf; border:1px solid rgba(200,168,106,.32);"
            " border-radius:9px 9px 2px 9px;"
        )
    else:
        wrap = "display:flex; justify-content:flex-start;"
        who, who_color, who_align = "ASISTENTE", "#c8a86a", ""
        bubble = (
            "background:rgba(255,255,255,.045); color:#d8cfba; border:1px solid rgba(255,255,255,.09);"
            " border-radius:9px 9px 9px 2px;"
        )
    return (
        f'<div class="sc-mensaje" data-propio="{int(is_user)}" style="{wrap}"><div style="max-width:82%;">'
        f"<div style=\"font-family:'Spline Sans Mono',monospace; font-size:10px; letter-spacing:.1em; color:{who_color}; margin-bottom:4px; {who_align}\">{who}</div>"
        f"<div style=\"padding:9px 13px; font-family:'EB Garamond',serif; font-size:14px; line-height:1.45; {bubble}\">{_e(text)}</div></div></div>"
    )


def _filacteria() -> None:
    """La cita del pie, en su cinta de pergamino."""
    ui.html('<div class="sc-filacteria">«Que tu orden de carga sea estable y tu juego, eterno.»</div>')


def _rotulo_html(texto: str, empresa: str) -> str:
    """Los rótulos simples cambian por CSS sin reconstruir los campos en edición."""
    if not empresa:
        return _e(texto)
    return f'<span class="sc-rotulo-forja">{_e(texto)}</span><span class="sc-rotulo-empresa">{_e(empresa)}</span>'


def _cabecera_de_seccion_html(emblema: str, titulo: str, *, empresa: str = "") -> str:
    return (
        f'<div class="sc-seccion-cab">{medallon_html(emblema, lado=52)}'
        f'<h2 class="sc-seccion-titulo">{_rotulo_html(titulo, empresa)}</h2></div>'
    )


def _tono_de_texto(color: str) -> str:
    """El mismo tono, aclarado para letra chica: el verde y el rojo de estado no llegan a 4,5:1 sobre el metal."""
    return f"color-mix(in oklab, {color} 72%, #fff)"


def _vacio_html(emblema: str, texto: str, tono: str = ACCENT, *, empresa: str = "") -> str:
    """Seam puro: una pantalla o un apartado sin nada que mostrar."""
    rotulo = _rotulo_html(texto, empresa)
    return f'<div class="sc-vacio" style="--sc-tono:{tono};">{emblema_html(emblema, 72)}<div>{rotulo}</div></div>'


def _mods_screen(mods: list[dict[str, Any]], callbacks: dict[str, Callable], search_query: str = "") -> None:
    """Full mod-management screen (search + toggles).

    Reuses ``build_mod_list`` so the existing ``on_mod_toggle`` controls stay
    reachable from the Forge shell instead of the "próxima iteración" placeholder
    (Codex P1 on #208). ``search_query`` pre-filtra la lista cuando el usuario
    llega desde el buscador del header (A1).
    """
    from .mod_list import build_mod_list

    # El título de la sección ya lo da el header del shell: acá sólo va la acción.
    # Chequeo on-demand de actualizaciones en Nexus → reactiva el badge del
    # sidebar (pending_updates). Espejo de "Detectar disputas" de Conflictos.
    on_check = _cb(callbacks, "on_check_updates")
    if on_check is not None:
        with ui.element("div").style("display:flex; justify-content:flex-end; margin-bottom:14px;"):
            upd_btn = (
                ui.element("button")
                .classes("sc-btn sc-btn--gold")
                .style("flex-shrink:0; padding:9px 18px; font-size:12px; letter-spacing:.06em;")
            )
            with upd_btn:
                ui.html("Buscar actualizaciones")
            upd_btn.on("click", lambda _=None: on_check())
    adapted = [
        {
            "name": m.get("name", "Mod desconocido"),
            "enabled": _derive_status(m) != "inactive",
            "version": str(m.get("version", "") or ""),
        }
        for m in mods
    ]
    with ui.element("section").classes("sc-placa sc-seccion sc-seccion--ancha"):
        build_mod_list(
            mods=adapted,
            on_toggle=callbacks.get("on_mod_toggle"),
            initial_query=search_query,
            on_diagnose=callbacks.get("on_mod_diagnose"),
            on_evaluate_eligibility=callbacks.get("on_mod_evaluate_eligibility"),
        )


def _conflicts_screen(
    conflicts: list[dict[str, Any]],
    callbacks: dict[str, Callable],
    resolved: list[dict[str, Any]] | None = None,
) -> None:
    """Pantalla de Conflictos: lista real de disputas + detección + resolver.

    Reemplaza el placeholder "próxima iteración" por los conflictos sin resolver
    (``conflicts_list`` del store, ya enriquecido con nombres de mods vía
    ``enrich_conflicts``). "Detectar disputas" (F5) corre el escaneo de assets
    del VFS y persiste los pares nuevos; "Resolver" abre un modal para anotar
    cómo se zanjó y dispara ``on_conflict_resolve(id, resolution)`` (F3). Las
    disputas ya resueltas se listan abajo con su nota (``resolved``).
    """
    resolved = resolved or []
    with ui.element("div").style(
        "display:flex; flex-wrap:wrap; align-items:center; gap:12px 16px; margin-bottom:14px;"
    ):
        ui.html(
            "<h2 style=\"margin:0; font-family:'Cinzel',serif; font-weight:700; font-size:17px; letter-spacing:.2em; color:#e7d6ad;\">SIN RESOLVER</h2>"
            f"<span style=\"font-family:'Spline Sans Mono',monospace; font-size:12px; color:{RED_SOFT};\">◆ {len(conflicts)}</span>"
            + divisor_linea_html("rgba(200,168,106,.4)")
        ).style(_FRAGMENTO)
        on_scan = _cb(callbacks, "on_conflict_scan")
        if on_scan is not None:
            scan_btn = (
                ui.element("button")
                .classes("sc-btn sc-btn--gold")
                .style("flex-shrink:0; padding:9px 18px; font-size:12px; letter-spacing:.06em;")
            )
            with scan_btn:
                ui.html(_rotulo_html("Detectar disputas", "Detectar conflictos"))
            scan_btn.on("click", lambda _=None: on_scan())
        # F6: análisis profundo de records vía xEdit (lento, requiere SSEEdit).
        # Estilo secundario para distinguirlo del escaneo liviano de arriba.
        on_deep = _cb(callbacks, "on_deep_conflict_scan")
        if on_deep is not None:
            deep_btn = (
                ui.element("button")
                .classes("sc-btn sc-btn--ghost")
                .style("flex-shrink:0; padding:9px 18px; font-size:12px; letter-spacing:.06em;")
            )
            with deep_btn:
                ui.html("Análisis profundo (xEdit)")
            deep_btn.on("click", lambda _=None: on_deep())
    if not conflicts:
        ui.html(
            _vacio_html(
                "conflicts",
                "No hay disputas — tu orden de carga está en paz.",
                GREEN,
                empresa="No hay conflictos pendientes.",
            )
        )
    else:
        on_resolve = _cb(callbacks, "on_conflict_resolve")
        with ui.element("div").classes("sc-placa sc-lista").style(f"--sc-tono:{RED};"):
            for c in conflicts:
                _conflict_row(c, on_resolve)

    # Las resueltas se muestran aunque no queden disputas activas (historial).
    _resolved_section(resolved)


def _resolved_section(resolved: list[dict[str, Any]]) -> None:
    """Historial de disputas ya resueltas, con la nota de cómo se zanjaron (F3)."""
    if not resolved:
        return
    with ui.element("div").style("display:flex; align-items:center; gap:16px; margin:26px 0 12px;"):
        ui.html(
            "<h3 style=\"margin:0; font-family:'Cinzel',serif; font-weight:700; font-size:14px; letter-spacing:.18em; color:#8fae86;\">RESUELTAS</h3>"
            f"<span style=\"font-family:'Spline Sans Mono',monospace; font-size:11px; color:{GREEN};\">◆ {len(resolved)}</span>"
            + divisor_linea_html("rgba(95,156,107,.35)")
        ).style(_FRAGMENTO)
    with ui.element("div").classes("sc-placa sc-lista").style(f"--sc-tono:{GREEN};"):
        for c in resolved:
            ui.html(_resolved_row_html(c))


def _resolved_row_html(c: dict[str, Any]) -> str:
    """Seam puro: fila de una disputa resuelta (mods + tipo + nota) como HTML."""
    nota = c.get("resolution")
    nota_html = _e(nota) if nota else '<span style="font-style:italic; color:#a7b0a0;">Sin nota</span>'
    return (
        '<div class="sc-fila">'
        f'<span style="width:8px; height:8px; border-radius:50%; background:{GREEN}; flex-shrink:0;"></span>'
        '<div style="flex:1; min-width:0;">'
        f"<div style=\"font-family:'Cinzel',serif; font-size:13px; color:#d9d2c0;\">{_e(c.get('mod_a', '?'))}"
        f' <span style="color:#8fae86;">✓</span> {_e(c.get("mod_b", "?"))}'
        f"<span style=\"font-family:'Spline Sans Mono',monospace; font-size:10.5px; color:#a7b0a0; margin-left:8px;\">{_e(c.get('type', ''))}</span></div>"
        f"<div style=\"font-family:'EB Garamond',serif; font-size:12.5px; color:#a7b0a0; margin-top:2px;\">{nota_html}</div>"
        "</div></div>"
    )


def _conflict_row(c: dict[str, Any], on_resolve: Callable | None) -> None:
    subtitle = str(c.get("type") or "Conflicto")
    if c.get("detected_at"):
        subtitle += f" · {c.get('detected_at')}"
    with ui.element("div").classes("sc-fila"):
        ui.html(
            f'<span style="color:{RED}; font-size:12px; flex-shrink:0;" aria-hidden="true">◆</span>'
            '<div style="flex:1; min-width:0;">'
            f"<div style=\"font-family:'Cinzel',serif; font-size:14px; color:#f1e6cf;\">{_e(c.get('mod_a', '?'))}"
            f'<span style="color:{RED_SOFT}; display:inline-flex; align-items:center; vertical-align:-2px; margin:0 4px;" aria-hidden="true">{_ICON_SWORDS}</span>'
            f"{_e(c.get('mod_b', '?'))}</div>"
            f"<div style=\"font-family:'Spline Sans Mono',monospace; font-size:10.5px; color:#b3a88f; margin-top:3px;\">{_e(subtitle)}</div>"
            "</div>"
        ).style(_FRAGMENTO)
        if on_resolve is not None:
            btn = (
                ui.element("button")
                .classes("sc-btn sc-btn--gold")
                .style("flex-shrink:0; padding:8px 16px; font-size:12px; letter-spacing:.06em;")
            )
            with btn:
                ui.html("Resolver")
            btn.on("click", lambda _=None, cc=c: _open_resolve_dialog(cc, on_resolve))


def _evidencia_para_habilitar(valor: object) -> str | None:
    """La evidencia del modal de «Habilitar orden de carga», o ``None`` si está vacía (no se llama al callback)."""
    texto = str(valor or "").strip()
    return texto or None


def _open_habilitar_orden_dialog(on_habilitar: Callable) -> None:
    """Confirmación de «Habilitar orden de carga» (rig MVP 2026-12-07, P11).

    Es un paso único por usuario: crea el registro que coordina quién puede tocar el orden de carga. El operador
    cierra antes cualquier otra versión de Sky-Claw y escribe qué verificó; sin ese texto «Habilitar» no llama a
    nada (el controlador vuelve a exigirlo).
    """
    card = "width:min(540px, 92vw); max-width:none; padding:22px 24px; color:#e8e2d4;"
    with (
        _dialogo_fuera_de_paneles("Habilitar orden de carga") as dialog,
        ui.element("div").classes(_TARJETA_MODAL).style(card),
    ):
        ui.html(
            "<div style=\"font-family:'Cinzel',serif; font-weight:700; font-size:15px; letter-spacing:.1em; color:#f1e6cf; margin-bottom:6px;\">HABILITAR ORDEN DE CARGA</div>"
            "<div style=\"font-family:'EB Garamond',serif; font-size:13.5px; color:#c9c0aa; line-height:1.45; margin-bottom:8px;\">"
            "Es un paso único para este usuario de Windows: Sky-Claw crea el registro que coordina quién puede ordenar los mods.</div>"
            "<div style=\"font-family:'EB Garamond',serif; font-size:13.5px; color:#f0d9a8; line-height:1.45; margin-bottom:14px;\">"
            "<strong>Antes de confirmar, cerrá cualquier otra versión de Sky-Claw</strong> (otra ventana, un ejecutable viejo "
            "o una copia de prueba). Si queda una abierta, las dos podrían tocar el orden de carga a la vez.</div>"
        )
        evidencia = (
            ui.textarea(
                placeholder="¿Qué verificaste? (obligatorio — p. ej. «cerré el Sky-Claw viejo; el Administrador de tareas no muestra otro»)"
            )
            .props("outlined autogrow dense dark")
            .classes("sc-campo")
            .style("width:100%; margin-bottom:16px;")
        )
        with ui.element("div").style("display:flex; gap:11px; justify-content:flex-end;"):
            cancel = (
                ui.element("button")
                .classes("sc-btn sc-btn--ghost")
                .style("padding:9px 18px; font-size:12px; letter-spacing:.08em;")
            )
            with cancel:
                ui.html("Cancelar")
            cancel.on("click", lambda _=None: dialog.close())
            ok = (
                ui.element("button")
                .classes("sc-btn sc-btn--gold")
                .style("padding:9px 18px; font-size:12px; letter-spacing:.08em;")
            )
            with ok:
                ui.html("Habilitar")

            def _confirm(_: Any = None) -> None:
                texto = _evidencia_para_habilitar(evidencia.value)
                if texto is None:
                    evidencia.props('error error-message="Escribí qué verificaste para poder habilitarlo."')
                    return
                on_habilitar(texto)
                dialog.close()

            ok.on("click", _confirm)
    dialog.open()


async def _abrir_recuperacion(on_recuperar: Callable) -> None:
    """Lee el token de la reserva AL ABRIR y lo fija en el modal (review #1152). Sin reserva, no abre nada."""
    leer = _CUTOVER_CALLBACKS.get("leer_reserva")
    token = await leer() if leer is not None else None
    if token:
        _open_recuperar_orden_dialog(on_recuperar, token)


def _open_recuperar_orden_dialog(on_recuperar: Callable, token: str) -> None:
    """Confirmación de «Recuperar orden de carga» (rig MVP 10/12, P24).

    Una corrida anterior de LOOT quedó sin cerrar y la reserva del orden de carga sigue tomada. El operador confirma
    que no queda nada vivo y cómo quedaron los archivos; sin ese texto no se llama a nada.
    """
    card = "width:min(540px, 92vw); max-width:none; padding:22px 24px; color:#e8e2d4;"
    with (
        _dialogo_fuera_de_paneles("Recuperar orden de carga") as dialog,
        ui.element("div").classes(_TARJETA_MODAL).style(card),
    ):
        ui.html(
            "<div style=\"font-family:'Cinzel',serif; font-weight:700; font-size:15px; letter-spacing:.1em; color:#f1e6cf; margin-bottom:6px;\">RECUPERAR ORDEN DE CARGA</div>"
            "<div style=\"font-family:'EB Garamond',serif; font-size:13.5px; color:#c9c0aa; line-height:1.45; margin-bottom:8px;\">"
            "Una corrida anterior de LOOT quedó sin cerrar y Sky-Claw no la da por terminada sola.</div>"
            "<div style=\"font-family:'EB Garamond',serif; font-size:13.5px; color:#f0d9a8; line-height:1.45; margin-bottom:14px;\">"
            "<strong>Antes de confirmar:</strong> en el Administrador de tareas no tiene que quedar ningún LOOT ni "
            "«SkyClawApp.exe --vfs-worker», y plugins.txt / loadorder.txt del perfil tienen que estar como los querés.</div>"
        )
        evidencia = (
            ui.textarea(
                placeholder="¿Qué verificaste? (obligatorio — p. ej. «no hay LOOT ni worker; plugins.txt igual que antes»)"
            )
            .props("outlined autogrow dense dark")
            .classes("sc-campo")
            .style("width:100%; margin-bottom:16px;")
        )
        with ui.element("div").style("display:flex; gap:11px; justify-content:flex-end;"):
            cancel = (
                ui.element("button")
                .classes("sc-btn sc-btn--ghost")
                .style("padding:9px 18px; font-size:12px; letter-spacing:.08em;")
            )
            with cancel:
                ui.html("Cancelar")
            cancel.on("click", lambda _=None: dialog.close())
            ok = (
                ui.element("button")
                .classes("sc-btn sc-btn--gold")
                .style("padding:9px 18px; font-size:12px; letter-spacing:.08em;")
            )
            with ok:
                ui.html("Recuperar")

            def _confirm(_: Any = None) -> None:
                texto = _evidencia_para_habilitar(evidencia.value)
                if texto is None:
                    evidencia.props('error error-message="Escribí qué verificaste para poder recuperarlo."')
                    return
                on_recuperar(texto, token)
                dialog.close()

            ok.on("click", _confirm)
    dialog.open()


def _open_resolve_dialog(c: dict[str, Any], on_resolve: Callable) -> None:
    """Modal para anotar CÓMO se resolvió la disputa antes de confirmar (F3).

    La nota es opcional (Enter/Confirmar con el campo vacío resuelve sin nota),
    y se persiste vía ``on_conflict_resolve(id, resolution)``.
    """
    cid = c.get("id")
    card = "width:min(540px, 92vw); max-width:none; padding:22px 24px; color:#e8e2d4;"
    with _dialogo_fuera_de_paneles("Resolver disputa") as dialog, ui.element("div").classes(_TARJETA_MODAL).style(card):
        ui.html(
            "<div style=\"font-family:'Cinzel',serif; font-weight:700; font-size:15px; letter-spacing:.1em; color:#f1e6cf; margin-bottom:6px;\">RESOLVER DISPUTA</div>"
            f"<div style=\"font-family:'EB Garamond',serif; font-size:13px; color:#c9c0aa; margin-bottom:14px;\">{_e(c.get('mod_a', '?'))}"
            f'<span style="color:{RED_SOFT}; display:inline-flex; align-items:center; vertical-align:-2px; margin:0 4px;" aria-hidden="true">{_ICON_SWORDS}</span>'
            f"{_e(c.get('mod_b', '?'))}</div>"
        )
        note = (
            ui.textarea(
                placeholder="¿Cómo se resolvió? (opcional — p. ej. «parche en xEdit», «orden ajustado con LOOT»)"
            )
            .props("outlined autogrow dense dark")
            .classes("sc-campo")
            .style("width:100%; margin-bottom:16px;")
        )
        with ui.element("div").style("display:flex; gap:11px; justify-content:flex-end;"):
            cancel = (
                ui.element("button")
                .classes("sc-btn sc-btn--ghost")
                .style("padding:9px 18px; font-size:12px; letter-spacing:.08em;")
            )
            with cancel:
                ui.html("Cancelar")
            cancel.on("click", lambda _=None: dialog.close())
            ok = (
                ui.element("button")
                .classes("sc-btn sc-btn--gold")
                .style("padding:9px 18px; font-size:12px; letter-spacing:.08em;")
            )
            with ok:
                ui.html("Resolver")

            def _confirm(_: Any = None) -> None:
                on_resolve(cid, str(note.value or "").strip())
                dialog.close()

            ok.on("click", _confirm)
    dialog.open()


_SETTINGS_SECRET_FIELDS: list[tuple[str, str, str]] = [
    ("llm_api_key", "ajustes.clave", "ajustes.vacio"),
    ("nexus_api_key", "ajustes.nexus_key", "ajustes.nexus"),
    ("search_api_key", "ajustes.brave_key", "ajustes.brave"),
    ("telegram_bot_token", "ajustes.telegram_key", "ajustes.telegram"),
]

_LBL = "font-family:'Cinzel',serif; font-size:11px; font-weight:600; letter-spacing:.18em; color:#b8a87e;"
_HINT = "font-family:'EB Garamond',serif; font-style:italic; font-size:13px; color:#b3a88f;"


def _entorno_secciones(snapshot: Any) -> list[tuple[str, list[tuple[str, str]]]]:
    """Seam puro: lo que el escaneo de entorno encontró, como secciones de ``(etiqueta, valor)``.

    Sin snapshot real devuelve ``[]`` —no se afirma nada antes del primer
    escaneo—; con snapshot, lo que NO se detectó se dice explícitamente en vez
    de omitirse. ``getattr`` defensivo: la store puede traer objetos que no son
    snapshots (tests, arranque).
    """
    tools = getattr(snapshot, "tools", None)
    if not isinstance(tools, dict):
        return []
    skyrim = getattr(snapshot, "skyrim", None)
    mo2 = getattr(snapshot, "mo2", None)
    filas_skyrim = (
        [
            (traducir("entorno.edicion"), str(getattr(skyrim.edition, "value", skyrim.edition))),
            (traducir("entorno.version"), str(skyrim.version) or traducir("entorno.ausente")),
            (traducir("entorno.ruta"), str(skyrim.path)),
        ]
        if skyrim is not None
        else [(traducir("entorno.estado"), traducir("entorno.faltante"))]
    )
    filas_mo2 = (
        [
            (traducir("entorno.ruta"), str(mo2.path)),
            (traducir("entorno.perfiles"), ", ".join(str(p) for p in mo2.profiles) or traducir("entorno.ninguno")),
        ]
        if mo2 is not None
        else [(traducir("entorno.estado"), traducir("entorno.faltante"))]
    )
    filas_tools = [(str(t.name), str(t.exe_path)) for t in tools.values()]
    filas_tools += [(str(m.name), traducir("entorno.ausente")) for m in getattr(snapshot, "missing", None) or []]
    return [
        ("SKYRIM", filas_skyrim),
        ("MOD ORGANIZER 2", filas_mo2),
        (traducir("entorno.herramientas"), filas_tools or [(traducir("entorno.estado"), traducir("entorno.ninguna"))]),
    ]


def _entorno_html(secciones: list[tuple[str, list[tuple[str, str]]]]) -> str:
    """Seam puro: las secciones del entorno como HTML (rutas en mono, todo escapado)."""
    bloques = ""
    for titulo, filas in secciones:
        filas_html = "".join(
            '<div style="display:flex; gap:12px; padding:3px 0;">'
            f"<span style=\"flex:0 0 96px; font-family:'EB Garamond',serif; font-size:13px; color:#b3a88f;\">{_e(etiqueta)}</span>"
            f"<span style=\"flex:1; min-width:0; font-family:'Spline Sans Mono',monospace; font-size:11px; color:#d8cfba; word-break:break-all;\">{_e(valor)}</span>"
            "</div>"
            for etiqueta, valor in filas
        )
        bloques += (
            '<div style="margin-top:14px;">'
            f"<div style=\"font-family:'Spline Sans Mono',monospace; font-size:10px; letter-spacing:.14em; color:#b8a87e; margin-bottom:4px;\">{_e(titulo)}</div>"
            f"{filas_html}</div>"
        )
    return bloques


def _open_documento_legal_dialog(documento: str) -> None:
    """Muestra un texto legal completo dentro de la app; si falta, dice dónde leerlo."""
    texto = leer_documento(documento)
    if texto is None:
        ui.notify(traducir("legal.error", url=URL_CODIGO), type="negative")
        return
    card = (
        "width:min(860px,92vw); max-width:92vw; max-height:86vh; padding:22px 24px; color:#e8e2d4;"
        "display:flex; flex-direction:column; gap:14px;"
    )
    with (
        _dialogo_fuera_de_paneles(traducir("legal." + documento)) as dialog,
        ui.element("div").classes(_TARJETA_MODAL).style(card),
    ):
        ui.label(traducir("legal." + documento)).props("role=heading aria-level=2").style(
            "font-family:'Cinzel',serif; font-weight:700; font-size:16px; color:#f1e6cf;"
        )
        # ``tabindex``: sin él, el texto no se puede recorrer con el teclado.
        with ui.element("div").classes("sc-scroll").props("tabindex=0").style("overflow:auto; min-height:0;"):
            ui.label(texto).style(
                "white-space:pre-wrap; overflow-wrap:anywhere; font-family:'Spline Sans Mono',monospace;"
                "font-size:12.5px; line-height:1.5; color:#d7c9ac;"
            )
        cerrar = (
            ui.element("button")
            .classes("sc-btn sc-btn--ghost")
            .style("align-self:flex-end; flex:none; padding:9px 18px; font-size:12px; letter-spacing:.08em;")
        )
        with cerrar:
            ui.html(traducir("nav.cerrar"))
        cerrar.on("click", lambda _=None: dialog.close())
    dialog.open()


def _selector_visual(
    nombre: str, opciones: dict[str, str], vigente: Callable[[], str], guardar: Callable[[str], Awaitable[str | None]]
) -> ui.toggle:
    selector = (
        ui.toggle(opciones, value=vigente())
        .classes("sc-toggle")
        .props("unelevated no-caps toggle-color=sc-tema toggle-text-color=sc-tema")
        .style("align-self:flex-start;")
    )
    selector.props["aria-label"] = nombre

    async def elegir(evento: Any) -> None:
        # Restituir la selección tras un error también dispara on_value_change.
        if evento.value == vigente():
            return
        selector.disable()
        try:
            error = await guardar(evento.value)
            if error is not None:
                if not selector.is_deleted:
                    selector.set_value(vigente())
                ui.notify(error, type="negative")
        finally:
            if not selector.is_deleted:
                selector.enable()

    selector.on_value_change(elegir)
    return selector


@ui.refreshable
def _selector_de_tema(on_tema: Callable[[str], Awaitable[str | None]]) -> None:
    """Sólo se repinta este control al cambiar la apariencia en otra ventana."""
    store = get_store()
    _selector_visual(
        traducir("ajustes.tema"),
        {k: traducir("tema." + k) for k in TEMAS},
        lambda: tema_vigente(store.get(CLAVE_TEMA)),
        on_tema,
    )


def _selector_modo_enterprise(on_modo: Callable[[str], Awaitable[str | None]]) -> None:
    store = get_store()

    def vigente() -> str:
        return modo_enterprise_vigente(store.get(CLAVE_MODO_ENTERPRISE))

    with _BloqueConTema("div").classes("sc-color-enterprise") as bloque:
        ui.label(traducir("ajustes.modo"))
        selector = _selector_visual(
            traducir("ajustes.modo"), {k: traducir("modo." + k) for k in MODOS_ENTERPRISE}, vigente, on_modo
        )

    def sincronizar() -> None:
        selector.set_value(vigente())

    bloque.al_cambiar(CLAVE_MODO_ENTERPRISE, sincronizar)


def _selector_idioma(guardar: Callable[[str], Awaitable[str | None]]) -> None:
    store = get_store()

    def vigente() -> str:
        return str(store.get(CLAVE_IDIOMA, "es"))

    with _BloqueConTema("div") as bloque:
        ui.label(traducir("idioma.etiqueta"))
        selector = _selector_visual(traducir("idioma.etiqueta"), IDIOMAS, vigente, guardar)
        ui.html(f'<div class="sc-ayuda" style="{_HINT}">{_e(traducir("idioma.aviso"))}</div>')
    bloque.al_cambiar(CLAVE_IDIOMA, lambda: selector.set_value(vigente()))


def _settings_screen(settings: dict[str, Any], callbacks: dict[str, Callable]) -> None:
    """Pantalla de Ajustes: identidad + proveedor IA + claves (persistidas).

    Reemplaza el placeholder "próxima iteración" al que navegaba el engranaje
    (A2). Reutiliza la semántica del wizard: secretos con "vacío = no cambiar"
    (badge Configurada/Sin clave desde keyring), provider/chat id/identidad al
    TOML vía ``on_settings_save`` → ``save_settings``.
    """
    identity = settings.get("identity") or {}
    key_status: dict[str, bool] = settings.get("key_status") or {}
    on_save = _cb(callbacks, "on_settings_save")
    inputs: dict[str, Any] = {}

    def _text_field(key: str, label: str, value: str = "", hint: str = "", password: bool = False) -> None:
        with ui.element("div").style("display:flex; flex-direction:column; gap:3px;"):
            badge = ""
            if password:
                configured = key_status.get(key, False)
                color, txt = (
                    ("#7fc08c", traducir("ajustes.configurada")) if configured else ("#a39a85", traducir("ajustes.sin"))
                )
                badge = (
                    f" <span style=\"font-family:'Spline Sans Mono',monospace; font-size:10px;"
                    f' color:{color};">[{_e(txt)}]</span>'
                )
            ui.html(f'<span style="{_LBL}">{_e(label)}{badge}</span>')
            inp = (
                ui.input(value=value)
                .classes("sc-campo w-full")
                .props("dense outlined dark" + (" type=password" if password else ""))
            )
            inp.props["aria-label"] = label
            if hint:
                ui.html(f'<span class="sc-ayuda" style="{_HINT}">{_e(hint)}</span>')
            inputs[key] = inp

    if _cb(callbacks, "on_abrir_mo2_wb315") is not None:
        ui.label(
            "Este es el Panel de una copia. Lo que cambies acá vale hasta que cierres Sky-Claw. Las claves no se guardan."
        ).style(f"{_HINT} margin-bottom:14px;")

    # El cambio de apariencia no envía ni reconstruye el formulario de credenciales.
    on_tema = _cb(callbacks, "on_tema")
    if on_tema is not None:
        with ui.element("section").classes("sc-placa sc-seccion"):
            ui.html(_cabecera_de_seccion_html("community_shaders", traducir("ajustes.tema")))
            _selector_de_tema(on_tema)
            on_modo = _cb(callbacks, "on_modo_enterprise")
            if on_modo is not None:
                _selector_modo_enterprise(on_modo)
            ui.html(f'<span class="sc-ayuda" style="{_HINT}">{_e(traducir("tema.ayuda"))}</span>')
            on_idioma = _cb(callbacks, "on_idioma")
            if on_idioma is not None:
                _selector_idioma(on_idioma)

    # ── Identidad (cierra A3: el header pinta estos valores) ──
    with ui.element("section").classes("sc-placa sc-seccion"):
        ui.html(
            _cabecera_de_seccion_html("martillo", traducir("ajustes.identidad"), empresa=traducir("ajustes.perfil"))
        )
        # Misma semántica que los secretos: save_settings ignora los vacíos,
        # así que el hint lo hace explícito (review Copilot en #221).
        _text_field(
            "user_display_name",
            traducir("ajustes.nombre"),
            str(identity.get("name") or ""),
            hint=traducir("ajustes.vacio"),
        )
        _text_field(
            "user_role", traducir("ajustes.rol"), str(identity.get("role") or ""), hint=traducir("ajustes.vacio")
        )

    # ── Proveedor IA + claves ──
    with ui.element("section").classes("sc-placa sc-seccion"):
        ui.html(_cabecera_de_seccion_html("cuervo", traducir("ajustes.proveedor")))
        # Receta .sc-toggle (styles.css). toggle-color/toggle-text-color = sc-tema,
        # un nombre SIN clase en Quasar: con el default (primary) la opción activa
        # recibe .bg-primary/.text-white, que son !important en la capa
        # quasar_importants de NiceGUI 3 y ningún !important sin capa del tema les
        # puede ganar (ancla en tests/test_gui_theme_contracts.py).
        provider_toggle = (
            ui.toggle(
                ["anthropic", "deepseek", "openai", "ollama"],
                value=str(settings.get("provider") or "deepseek"),
            )
            .classes("sc-toggle")
            .props("unelevated toggle-color=sc-tema toggle-text-color=sc-tema")
            .style("align-self:flex-start;")
        )
        for key, label, hint in _SETTINGS_SECRET_FIELDS:
            _text_field(key, traducir(label), hint=traducir(hint), password=True)
        # A diferencia de los secretos, el chat id se persiste tal cual (vaciar
        # el campo quita el destino de notificaciones).
        _text_field(
            "telegram_chat_id",
            "TELEGRAM CHAT ID",
            str(settings.get("telegram_chat_id") or ""),
            hint=traducir("ajustes.destino"),
        )

    # ── Aprobaciones (preferencia persistida de «Modo local») ──
    with ui.element("section").classes("sc-placa sc-seccion"):
        ui.html(_cabecera_de_seccion_html("pending", traducir("ajustes.aprobaciones")))
        aprobaciones_toggle = (
            ui.toggle(
                {False: traducir("ajustes.ritual"), True: traducir("ajustes.auto_ritual")},
                value=settings.get("modo_local_defecto") is True,
            )
            .classes("sc-toggle")
            .props("unelevated toggle-color=sc-tema toggle-text-color=sc-tema")
            .style("align-self:flex-start;")
        )
        ui.html(f'<span class="sc-ayuda" style="{_HINT}">{_e(traducir("ajustes.aviso_local"))}</span>')
        descargas_toggle = (
            ui.toggle(
                {False: traducir("ajustes.descarga"), True: traducir("ajustes.auto_descarga")},
                value=settings.get("descargas_auto") is True,
            )
            .classes("sc-toggle")
            .props("unelevated toggle-color=sc-tema toggle-text-color=sc-tema")
            .style("align-self:flex-start;")
        )
        ui.html(f'<span class="sc-ayuda" style="{_HINT}">{_e(traducir("ajustes.aviso_descarga"))}</span>')

    # ── Guardar ──
    if on_save is not None:

        def _collect_and_save(_: Any = None) -> None:
            payload = {key: str(inp.value or "") for key, inp in inputs.items()}
            payload["llm_provider"] = str(provider_toggle.value or "")
            payload[CONFIG_KEY_MODO_LOCAL_DEFECTO] = "true" if aprobaciones_toggle.value is True else "false"
            payload[CONFIG_KEY_DESCARGAS_AUTO] = "true" if descargas_toggle.value is True else "false"
            on_save(payload)

        btn = (
            ui.element("button")
            .classes("sc-btn sc-btn--gold")
            .style("align-self:flex-start; padding:11px 24px; letter-spacing:.08em;")
        )
        with btn:
            ui.html(traducir("ajustes.guardar"))
        btn.on("click", _collect_and_save)

    # ── Entorno detectado (sólo lectura) ──
    entorno = _entorno_html(_entorno_secciones(get_store().get(STORE_KEY_ENV)))
    if entorno:
        with ui.element("section").classes("sc-placa sc-seccion").style("margin-top:22px;"):
            ui.html(
                f"{_cabecera_de_seccion_html('space', traducir('ajustes.entorno'))}"
                f'<div style="{_HINT} margin-top:10px;">{_e(traducir("ajustes.lectura"))}</div>'
                f"{entorno}"
            )

    with ui.element("section").classes("sc-placa sc-seccion"):
        ui.html(_cabecera_de_seccion_html("mods", traducir("ajustes.acerca")))
        crear_tarjeta_acerca_de(_open_documento_legal_dialog)


# "unvalidated": descarga entregada que Nexus no pudo confirmar con md5_search (rig MVP 2026-12-07, P9).
_STATUS_COLORS = {
    "ok": GREEN,
    "success": GREEN,
    "registered": GREEN,
    "unvalidated": ACCENT,
    "failed": RED,
    "error": RED,
}

# Etiqueta legible de estado en el registro de la Puerta (D6): el color y el rombo
# son decoración, la etiqueta es la señal. Cubre los estados del mapa de color;
# el fallback es el valor crudo del backend (nunca inventado).
_STATUS_LABELS: dict[str, str] = {
    "ok": "OK",
    "success": "OK",
    "registered": "REGISTRADO",
    "unvalidated": "SIN VALIDAR",
    "failed": "FALLÓ",
    "error": "ERROR",
}


def _downloads_screen(downloads: dict[str, Any], callbacks: dict[str, Callable]) -> None:
    """Pantalla de Descargas: aprobación HITL pendiente + registro de actividad.

    Reemplaza el último placeholder "próxima iteración". La "Puerta de
    Aprobación" muestra inline la solicitud de descarga parkeada en
    ``STORE_KEY_PENDING_HITL`` (incluida la URL, que el modal global no
    muestra) con Aprobar/Denegar vía ``on_hitl_respond``; el "Registro de la
    Puerta" lista el ``task_log`` real del registry (instalaciones, updates,
    syncs y descargas fallidas).
    """
    pending = downloads.get("pending") or None
    history: list[dict[str, Any]] = downloads.get("history") or []
    on_respond = _cb(callbacks, "on_hitl_respond")

    # ── Pedir por id (PR-10, rig MVP 2026-12-07, P6b) ──
    # Misma tool que el agente (`download_mod`): la solicitud cae en la Puerta de abajo y hay que aprobarla.
    on_pedir = _cb(callbacks, "on_descarga_por_id")
    if on_pedir is not None:
        with ui.element("section").classes("sc-placa sc-seccion"):
            ui.html(_cabecera_de_seccion_html("cuervo", "Pedir una descarga de Nexus"))
            with ui.element("div").style("display:flex; gap:10px; align-items:flex-start; flex-wrap:wrap;"):
                campo_id = (
                    ui.input(placeholder="Número o enlace del mod (Skyrim SE)")
                    .props('dense outlined dark aria-label="Número o enlace del mod (Skyrim SE)"')
                    .classes("sc-campo")
                    .style("flex:2; min-width:240px;")
                )
                campo_archivo = (
                    ui.input(placeholder="Número de archivo (opcional)")
                    .props('dense outlined dark aria-label="Número de archivo (opcional)"')
                    .classes("sc-campo")
                    .style("flex:1; min-width:160px;")
                )
                pedir = (
                    ui.element("button")
                    .classes("sc-btn sc-btn--gold")
                    .style("padding:9px 18px; font-size:12px; letter-spacing:.06em;")
                )
                with pedir:
                    ui.html("Pedir descarga")
                pedir.on(
                    "click",
                    lambda _=None: on_pedir(str(campo_id.value or ""), str(campo_archivo.value or "")),
                )
            ui.html(
                f'<span style="{_HINT}">Sin número de archivo se baja el archivo principal. '
                "Antes de bajar nada vas a tener que aprobarlo acá abajo.</span>"
            )

    # ── Puerta de aprobación ──
    ui.html(
        '<div style="display:flex; align-items:center; gap:16px; margin-bottom:14px;">'
        "<h2 style=\"margin:0; font-family:'Cinzel',serif; font-weight:700; font-size:17px; letter-spacing:.2em; color:#e7d6ad;\">SOLICITUD PENDIENTE</h2>"
        f"{divisor_linea_html('rgba(200,168,106,.4)')}</div>"
    )
    if pending:
        with ui.element("div").style("max-width:860px; margin-bottom:24px;"):
            _edicto(pending, on_respond)
    else:
        ui.html(
            _vacio_html(
                "pending",
                "El guardián descansa — no hay descargas esperando aprobación.",
                GREEN,
                empresa="No hay descargas pendientes de aprobación.",
            )
        )

    # ── Registro de la Puerta ──
    registro = _rotulo_html("REGISTRO DE LA PUERTA", "Historial de actividad")
    ui.html(
        '<div style="display:flex; align-items:center; gap:16px; margin:8px 0 14px;">'
        f"<h3 style=\"margin:0; font-family:'Cinzel',serif; font-weight:700; font-size:14px; letter-spacing:.18em; color:#c9b998;\">{registro}</h3>"
        f"<span style=\"font-family:'Spline Sans Mono',monospace; font-size:11px; color:#b3a88f;\">{len(history)}</span>"
        f"{divisor_linea_html('rgba(200,168,106,.25)')}</div>"
    )
    if not history:
        ui.html(
            "<div style=\"font-family:'EB Garamond',serif; font-style:italic; color:#b3a88f; padding:8px 0 20px;\">"
            "Aún no hay actividad registrada — instalaciones, actualizaciones y sincronizaciones aparecerán acá.</div>"
        )
        return
    with ui.element("div").classes("sc-placa sc-lista"):
        for row in history:
            ui.html(_task_log_row_html(row))


def _task_log_row_html(row: dict[str, Any]) -> str:
    """Seam puro: fila del Registro de la Puerta como HTML (testeable sin UI)."""
    status = str(row.get("status") or "")
    color = _STATUS_COLORS.get(status.lower(), "#c2b48f")
    subject = str(row.get("mod_name") or row.get("detail") or "")
    # El rombo ◆ reemplaza al dot CSS plano: ya no es una suerte de punto decorativo
    # sino el vocabulario de estado compartido con el hero y los badges de Disputas
    # (D6). POR ACCESIBILIDAD el rombo es decorativo (`aria-hidden="true"`) y la
    # señal semántica real es el texto a su lado (status visible). El color se
    # reserva como redundancia (quien ve hueco ya tiene qué es).
    # Mapa de estado → etiqueta legible: el color solo la matiza.
    label = _STATUS_LABELS.get(status.lower(), status)
    tinta = _tono_de_texto(color)
    estado = status.lower() if status.lower() in _STATUS_COLORS else "otro"

    return (
        f'<div class="sc-fila" data-resultado="{estado}">'
        f'<span style="color:{color}; flex-shrink:0; font-size:11px;" aria-hidden="true">◆</span>'
        f"<span style=\"font-family:'Spline Sans Mono',monospace; font-size:11px; color:{tinta}; min-width:88px;\">{_e(row.get('action', ''))}</span>"
        f'<span style="font-family:\'Spline Sans Mono\',monospace; font-size:10.5px; color:{tinta};" aria-hidden="false">[{_e(label)}]</span>'
        f"<span style=\"flex:1; min-width:0; font-family:'EB Garamond',serif; font-size:13px; color:#d9d2c0;"
        f' overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">{_e(subject)}</span>'
        f"<span style=\"font-family:'Spline Sans Mono',monospace; font-size:10.5px; color:#b3a88f;\">{_e(row.get('created_at', ''))}</span>"
        "</div>"
    )


def _placeholder(section: str, callbacks: dict[str, Callable]) -> None:
    with ui.element("div").style(
        "display:flex; flex-direction:column; align-items:center; justify-content:center; padding:90px 0; gap:14px;"
    ):
        ui.html(
            f'<div style="opacity:.6;">{emblema_html("martillo", 72)}</div>'
            f"<div style=\"font-family:'Cinzel',serif; font-size:24px; letter-spacing:.1em; color:#e7d6ad;\">{_e(section)}</div>"
            "<div style=\"font-family:'EB Garamond',serif; font-style:italic; color:#b3a88f;\">Esta cámara de la forja llega en la próxima iteración.</div>"
        )
        on_nav = _cb(callbacks, "on_navigate")
        if on_nav:
            b = (
                ui.element("button")
                .classes("sc-btn sc-btn--gold")
                .style("margin-top:8px; padding:11px 22px; letter-spacing:.08em;")
            )
            with b:
                ui.html("Volver al Panel")
            b.on("click", lambda _=None: on_nav("Dashboard"))
