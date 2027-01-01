"""Shared GUI utilities and constants."""

from __future__ import annotations

from pathlib import Path

from nicegui import Client, ui
from nicegui.element import Element

from sky_claw.app.gui.controllers.apariencia import (
    CLAVE_MODO_ENTERPRISE,
    CLAVE_TEMA,
    ENTERPRISE,
    HIELO,
    OSCURO,
    modo_enterprise_vigente,
)
from sky_claw.app.gui.state import ReactiveStore, get_store

CSS_PATH = Path(__file__).parent / "styles.css"
ASSETS_PATH = Path(__file__).parent / "assets"
MAX_CHAT_MESSAGES = 500

#: ``ui.html`` envuelve su contenido en un ``<div>`` de bloque propio. Un
#: fragmento con VARIOS hijos de nivel superior pensados como ítems del flex/grid
#: del contenedor (ícono + etiqueta + contador, índice + nombre + estado…) queda
#: adentro de ese div: el flex no los alcanza y se apilan (ícono arriba, etiqueta
#: abajo, ``flex:1`` sin efecto). Con ``display:contents`` el wrapper no genera
#: caja y sus hijos pasan a ser ítems del flex/grid real. Vive acá —y no en un
#: view— para que TODO el paquete GUI (shell Forge y wizard) comparta la MISMA
#: constante: el ancla ``tests/test_gui_theme_contracts.py`` prohíbe el literal
#: suelto en cualquier .py de la GUI, así el mecanismo no se duplica ni envejece.
_FRAGMENTO = "display:contents"
_CLASES_TEMA = {HIELO: "sc-hielo", ENTERPRISE: "sc-enterprise"}


def aplicar_tema(elemento: Element, store: ReactiveStore) -> None:
    """Cambia sólo las clases de apariencia. Forja usa los estilos base."""
    tema = store.get(CLAVE_TEMA)
    for clave, clase in _CLASES_TEMA.items():
        if tema == clave:
            elemento.classes(add=clase)
        else:
            elemento.classes(remove=clase)
    if tema == ENTERPRISE and modo_enterprise_vigente(store.get(CLAVE_MODO_ENTERPRISE)) == OSCURO:
        elemento.classes(add="sc-oscuro")
    else:
        elemento.classes(remove="sc-oscuro")


def vincular_tema(client: Client, store: ReactiveStore) -> None:
    """Un vínculo por ventana, fuera del árbol que main_page reconstruye."""

    def actualizar() -> None:
        aplicar_tema(client.content, store)
        # Quasar lleva los diálogos a <body>. Son hijos directos del layout,
        # así que no recorremos la lista de mods ni suscribimos cada diálogo.
        for elemento in client.layout:
            if isinstance(elemento, ui.dialog):
                aplicar_tema(elemento, store)

    actualizar()
    cancelar_tema = store.subscribe(CLAVE_TEMA, actualizar)
    cancelar_modo = store.subscribe(CLAVE_MODO_ENTERPRISE, actualizar)

    def desvincular() -> None:
        cancelar_tema()
        cancelar_modo()

    client.on_delete(desvincular)


def _load_css() -> None:
    """Wire the Nordic theme (webfonts + stylesheet + UI-sound shim) once per client.

    Idempotent on purpose: ``main_page`` is a ``@ui.refreshable`` and the wizard
    also calls this, so without a guard every refresh would inject a *duplicate*
    ``<style>``/``<link>`` and the head would grow without bound. We tag the live
    client and bail on later calls within the same page load.
    """
    try:
        client = ui.context.client
    except Exception:  # noqa: BLE001 — no client context (e.g. unit tests)
        client = None
    if client is not None:
        if getattr(client, "_skyclaw_theme_loaded", False):
            return
        client._skyclaw_theme_loaded = True
        vincular_tema(client, get_store())

    # Recolour Quasar's brand palette to Nordic gold. NiceGUI's default
    # --q-primary is a blue (#5898d4) that wins the cascade on every
    # default-coloured control (buttons, spinners, focus rings), so fighting it
    # per-component with class CSS is whack-a-mole; recolouring the variable
    # flips them all at once. Dark gold keeps Quasar's white button text at
    # WCAG-AA contrast.
    ui.colors(primary="#8b6d23", secondary="#5d4037", accent="#ff9d00", dark="#0b0e14")

    # Webfonts empaquetadas (Cinzel display / EB Garamond cuerpo / Noto Sans
    # Runic / Spline Sans Mono). Se sirven offline desde gui/assets/fonts vía
    # add_static_files("/assets") para que el .exe congelado renderice el tema
    # sin una sola llamada de red al arrancar. (MedievalSharp se retiró: estaba
    # empaquetada y nunca aplicada — A3 del roadmap GUI.)
    ui.add_head_html('<link rel="stylesheet" href="/assets/fonts/fonts.css">')
    ui.add_head_html('<script src="/assets/voz.js"></script>')

    # Con Windows en otro idioma, el navegador abre su cartel de traducir encima de la app. Aceptarlo la
    # congela: el traductor reemplaza los nodos de texto y Vue sigue escribiendo en los que ya no están.
    ui.add_head_html('<meta name="google" content="notranslate">')

    # Seam global de sonido: los botones CTA lo invocan en click
    # (`playSkyrimSound('click')` en views/components/buttons.py); sin él cada
    # interacción lanzaba ReferenceError en consola. No-op silencioso por defecto
    # (no hay sfx empaquetado todavía — D5 del roadmap) pero único seam, así
    # cablear una cue real más adelante no toca las vistas.
    ui.add_body_html("<script>window.playSkyrimSound = window.playSkyrimSound || function (_type) {};</script>")

    if CSS_PATH.exists():
        ui.add_css(CSS_PATH.read_text(encoding="utf-8"))
