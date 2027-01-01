"""Mod list view — toggle-based mod management with Nordic styling.

Renders the list of installed mods with on/off switches, search bar,
and visual status indicators. Designed for novice users.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from nicegui import ui

from sky_claw.app.gui.gui_helpers import _FRAGMENTO
from sky_claw.app.gui.ornaments import medallon_html
from sky_claw.app.gui.task_tracking import create_tracked_task

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sky_claw.local.mo2.vfs import MO2Controller  # noqa: F401

logger = logging.getLogger(__name__)


def _filter_mods(mods: list[dict[str, Any]], term: str) -> list[dict[str, Any]]:
    """Filtra mods por coincidencia parcial (case-insensitive) en el nombre.

    Seam puro (sin NiceGUI) reutilizado por el buscador del header (A1) y por el
    input de la propia lista, para que ambos apliquen exactamente la misma
    semántica de filtrado. Término vacío ⇒ devuelve la lista intacta.
    """
    needle = (term or "").strip().lower()
    if not needle:
        return mods
    return [m for m in mods if needle in m.get("name", "").lower()]


def build_mod_list(
    mods: list[dict[str, Any]],
    on_toggle: Callable[[str, bool], Awaitable[None]] | None = None,
    on_search: Callable[[str], Awaitable[list[dict[str, Any]]]] | None = None,
    initial_query: str = "",
    on_diagnose: Callable[[str], None] | None = None,
    on_evaluate_eligibility: Callable[[str], None] | None = None,
) -> None:
    """Build the mod list panel with toggles and search.

    Args:
        mods: List of mod dicts with keys: name, enabled, version, nexus_id (optional).
        on_toggle: Callback(mod_name, new_enabled_state).
        on_search: Callback(search_term) -> filtered mods.
        initial_query: Término de búsqueda inicial (p. ej. tecleado en el buscador
            del header, A1). Pre-rellena el input y pre-filtra la lista.
        on_diagnose: Callback(mod_name) del botón «Diagnosticar parallax» de cada fila
            (NP-A0i, #817). ``None`` ⇒ la fila no muestra el botón: nunca un control que
            no hace nada.
        on_evaluate_eligibility: Callback(mod_name) del botón «Evaluar elegibilidad de parallax».
    """
    # ── Header ────────────────────────────────────────────────────────
    with ui.element("div").classes("sky-modlist-header"):
        ui.html(medallon_html("mods", lado=52)).style(_FRAGMENTO)
        ui.label("Mods instalados").classes("sky-section-title")
        ui.label(str(len(mods))).classes("sky-badge-count")

    # ── Search Bar ────────────────────────────────────────────────────
    search_input = (
        ui.input(placeholder="Buscar mod…", value=initial_query)
        .classes("sc-campo w-full")
        # debounce: cada búsqueda redibuja la lista, y una por tecla dejaba la app varios segundos atrás con 900 mods.
        .props('dense outlined dark debounce=300 aria-label="Filtrar mods instalados"')
    )
    # Ícono de Quasar en el slot prepend en vez del emoji 🔍 del placeholder: el
    # emoji se pinta con la pila de color del SO y rompe el tema (misma regla
    # que el inventario de glifos del shell Forge).
    with search_input.add_slot("prepend"):
        ui.icon("search", size="1.1rem").style("color:#8a7f6a;")

    # ── Mod List Container ────────────────────────────────────────────
    mod_container = ui.element("div").classes("sky-modlist-container")

    def _render_mods(mod_list: list[dict[str, Any]]) -> None:
        mod_container.clear()
        with mod_container:
            if not mod_list and mods:
                ui.label("Ningún mod coincide con la búsqueda.").classes("sky-modlist-empty")
                return
            if not mod_list:
                # P18 (rig MVP 2026-12-10): no se ofrece arrastrar archivos — ningún elemento los
                # recibe. Ancla: tests/test_mod_list_sin_promesa_de_arrastre.py.
                ui.label(
                    "Sky-Claw no instaló mods todavía. Para instalar uno, pedíselo al Asistente con la ruta "
                    "del archivo .zip o .7z (por ejemplo, el que bajaste en Descargas)."
                ).classes("sky-modlist-empty")
                return

            for mod in mod_list:
                _build_mod_row(mod, on_toggle, on_diagnose, on_evaluate_eligibility)

    # Render inicial ya filtrado por el término que llega del header (A1).
    _render_mods(_filter_mods(mods, initial_query))

    # ── Search filtering ──────────────────────────────────────────────
    def _on_search_change(e: Any) -> None:
        _render_mods(_filter_mods(mods, e.value or ""))

    search_input.on_value_change(_on_search_change)


def _build_mod_row(
    mod: dict[str, Any],
    on_toggle: Callable[[str, bool], Awaitable[None]] | None,
    on_diagnose: Callable[[str], None] | None = None,
    on_evaluate_eligibility: Callable[[str], None] | None = None,
) -> None:
    """Render a single mod row with a toggle switch."""
    mod_name = mod.get("name", "Mod desconocido")
    is_enabled = mod.get("enabled", True)
    version = mod.get("version", "")

    with ui.element("div").classes("sky-mod-row" + (" sky-mod-row--disabled" if not is_enabled else "")):
        # Toggle
        switch = ui.switch(value=is_enabled).classes("sky-mod-toggle")
        switch.props["aria-label"] = f"Activar {mod_name}"
        if on_toggle:
            switch.on_value_change(
                lambda e, name=mod_name: create_tracked_task(on_toggle(name, e.value), name=f"gui-toggle-{name}")
            )
        else:
            # Sin handler el switch sería un control engañoso (NiceGUI lo
            # togglearía client-side sin persistir nada) — se muestra el
            # estado pero deshabilitado hasta que el caller cablee on_toggle.
            switch.props("disable")

        # Name + version
        with ui.element("div").classes("sky-mod-info"):
            ui.label(mod_name).classes("sky-mod-name")
            if version:
                ui.label(f"v{version}").classes("sky-mod-version")

        # NP-A0i (#817): diagnóstico del perfil para el generador nativo de parallax. Solo lectura.
        if on_diagnose is not None:
            # sc-tema (contrato de tema, test_gui_theme_contracts): sin clase en Quasar, así .text-primary !important no pisa el color
            # que le da styles.css.
            ui.button(
                icon="troubleshoot",
                on_click=lambda _=None, name=mod_name: on_diagnose(name),
            ).props("flat dense round size=sm color=sc-tema text-color=sc-tema").props(
                # Botón solo-ícono: el tooltip no le da nombre accesible; el aria-label sí.
                'aria-label="Diagnosticar parallax"'
            ).classes("sky-mod-diagnose").tooltip(
                "Diagnosticar parallax: ¿algún mod tapa lo que el generador mediría o publicaría?"
            )

        if on_evaluate_eligibility is not None:
            ui.button(
                icon="fact_check",
                on_click=lambda _=None, name=mod_name: on_evaluate_eligibility(name),
            ).props("flat dense round size=sm color=sc-tema text-color=sc-tema").props(
                'aria-label="Evaluar elegibilidad de parallax"'
            ).classes("sky-mod-diagnose").tooltip(
                "Evaluar elegibilidad de parallax: ¿las mallas del perfil usarían las texturas de este mod?"
            )

        # Status indicator
        if is_enabled:
            ui.icon("check_circle", size="1.2rem").classes("sky-mod-status-ok")
        else:
            ui.icon("remove_circle_outline", size="1.2rem").classes("sky-mod-status-off")
