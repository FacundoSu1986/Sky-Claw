"""Las demás pantallas de la Forja: aprobaciones, avisos, campos, menú lateral y listas.

Cada test ancla una propiedad de TODA la familia, enumerada por AST o por el catálogo, y no el caso que la
motivó: *una solicitud se aprueba en la misma pieza en todos lados*, *un aviso es una placa con su × adentro*,
*un campo se lee sobre el fondo oscuro* y *el menú no esconde ninguna sección*.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from nicegui import Client, core, ui

from sky_claw.app.gui.controllers import etapa9_estado
from sky_claw.app.gui.state.reactive_store import reset_store_for_tests
from sky_claw.app.gui.views import forge_dashboard as fd
from sky_claw.app.gui.views.sections import guia_etapa9

_GUI = Path(fd.__file__).resolve().parent.parent
_STYLES = re.sub(r"/\*.*?\*/", "", (_GUI / "styles.css").read_text(encoding="utf-8"), flags=re.DOTALL)
_FORGE = ast.parse((_GUI / "views" / "forge_dashboard.py").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _store_limpio() -> Iterator[None]:
    reset_store_for_tests()
    yield
    reset_store_for_tests()


@contextlib.contextmanager
def _dibujar(monkeypatch: pytest.MonkeyPatch, pintar: Callable[[], None]) -> Iterator[Client]:
    monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
    with Client(ui.page("/pantalla"), request=None) as cliente:
        pintar()
        yield cliente
    cliente.delete()


def _contenido(cliente: Client) -> str:
    return "\n".join(str(getattr(e, "content", "")) for e in cliente.elements.values())


def _funciones() -> dict[str, ast.FunctionDef]:
    return {n.name: n for n in ast.walk(_FORGE) if isinstance(n, ast.FunctionDef)}


def _cadena(expresion: ast.expr) -> tuple[str, dict[str, str]]:
    """``ui.input(...).props("a").classes("b")`` → (``input``, texto literal de cada eslabón)."""
    textos: dict[str, str] = {}
    actual = expresion
    while isinstance(actual, ast.Call) and isinstance(actual.func, ast.Attribute):
        literales = [str(c.value) for a in actual.args for c in ast.walk(a) if isinstance(c, ast.Constant)]
        if isinstance(actual.func.value, ast.Name) and actual.func.value.id == "ui":
            return actual.func.attr, textos
        textos[actual.func.attr] = " ".join([textos.get(actual.func.attr, ""), *literales])
        actual = actual.func.value
    return "", {}


# ── La solicitud de aprobación ──────────────────────────────────────────────────
_SOLICITUDES: list[tuple[dict[str, str], str]] = [
    ({"category": "download", "url": "https://x/y.zip"}, "sc-lacre--red"),
    ({"url": "https://x/y.zip"}, "sc-lacre--red"),
    ({"category": "tool_execution"}, "sc-lacre--instalacion"),
    ({"category": "sandbox_promotion"}, "sc-lacre--instalacion"),
    ({}, "sc-lacre--instalacion"),
]


@pytest.mark.parametrize(("pedido", "lacre"), _SOLICITUDES)
async def test_el_edicto_lleva_el_lacre_de_lo_que_pide_y_sus_dos_botones(
    monkeypatch: pytest.MonkeyPatch, pedido: dict[str, str], lacre: str
) -> None:
    """El lacre acompaña al rótulo (red o instalación); los botones llevan el id de ESTA solicitud."""
    respuestas: list[tuple[str, bool]] = []
    pending = {"request_id": "r-1", "reason": "motivo", **pedido}

    with _dibujar(monkeypatch, lambda: fd._edicto(pending, lambda r, a: respuestas.append((r, a)))) as cliente:
        html = _contenido(cliente)
        botones = [e for e in cliente.elements.values() if "sc-btn" in e.classes]
        for boton in botones:
            (escucha,) = boton._event_listeners.values()
            escucha.handler(None)

    assert re.findall(r"sc-lacre--\w+", html) == [lacre]
    assert "motivo" in html
    assert respuestas == [("r-1", False), ("r-1", True)]


async def test_un_edicto_sin_quien_responda_no_ofrece_botones(monkeypatch: pytest.MonkeyPatch) -> None:
    with _dibujar(monkeypatch, lambda: fd._edicto({"request_id": "r"}, None)) as cliente:
        assert not [e for e in cliente.elements.values() if "sc-btn" in e.classes]


# ── Los avisos ──────────────────────────────────────────────────────────────────
#: Todo panel con × (la misma familia de ``test_gui_cierre_de_avisos.py``).
_AVISOS = {
    "_ritual_feedback_panel",
    "_ritual_loot_result_panel",
    "_ritual_preflight_panel",
    "_parallax_diagnostico_panel",
    "_bodyslide_eleccion_panel",
}
_DE_LA_PLACA = re.compile(r"(?:^|;|\")\s*(?:background|border|border-radius|box-shadow)\s*:")


def test_todo_aviso_es_una_placa_que_contiene_a_su_x() -> None:
    """La fila que contiene la × es la placa: si la placa fuera un hermano, la × quedaría flotando afuera."""
    funciones = _funciones()
    con_x = {n for n, f in funciones.items() if any(getattr(c, "value", "") == "sc-dismiss" for c in ast.walk(f))}

    placas: set[str] = set()
    for nombre in con_x:
        for nodo in ast.walk(funciones[nombre]):
            if not isinstance(nodo, ast.With):
                continue
            _, textos = _cadena(nodo.items[0].context_expr)
            es_la_fila = any(isinstance(h, ast.Assign) and "sc-dismiss" in ast.dump(h) for h in nodo.body)
            if es_la_fila and textos.get("classes", "").split() == ["sc-placa", "sc-aviso"]:
                placas.add(nombre)

    assert con_x == _AVISOS
    assert placas == _AVISOS


def test_ningun_aviso_redibuja_la_placa_en_linea() -> None:
    for nombre in _AVISOS:
        for nodo in ast.walk(_funciones()[nombre]):
            if isinstance(nodo, ast.Assign) and getattr(nodo.targets[0], "id", "") in {"wrap", "card"}:
                texto = "".join(str(c.value) for c in ast.walk(nodo.value) if isinstance(c, ast.Constant))
                assert not _DE_LA_PLACA.search(texto), f"{nombre}: {texto}"


# ── Los campos ──────────────────────────────────────────────────────────────────
#: Los dos campos que se dibujan solos: van sin borde de Quasar dentro de una caja propia.
_CAMPOS_CON_CAJA_PROPIA = {("views/forge_dashboard.py", "nav.buscar_nombre"), ("views/forge_dashboard.py", "Habla")}


def test_todo_campo_del_shell_se_lee_sobre_fondo_oscuro() -> None:
    """Sin ``dark``, Quasar escribe el texto en negro: sobre las ventanas oscuras no se veía lo que se tipeaba."""
    vistos = 0
    exentos: set[tuple[str, str]] = set()
    for archivo in sorted((_GUI / "views").rglob("*.py")):
        relativo = archivo.relative_to(_GUI).as_posix()
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        internos = {id(n.func.value) for n in ast.walk(arbol) if isinstance(n, ast.Call) and hasattr(n.func, "value")}
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.Call) or id(nodo) in internos:
                continue
            tipo, textos = _cadena(nodo)
            if tipo not in {"input", "textarea", "select", "number"}:
                continue
            vistos += 1
            assert "dark" in textos.get("props", "").split(), f"{relativo}: {ast.unparse(nodo)[:90]}"
            if "sc-campo" not in textos.get("classes", "").split():
                exentos.add((relativo, re.findall(r"placeholder=(?:traducir\()?'([\w.]+)", ast.unparse(nodo))[0]))

    assert vistos >= 12, "el censo no está mirando los campos"
    assert exentos == _CAMPOS_CON_CAJA_PROPIA


# ── La guía de DynDOLOD ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("checklist", [None, {"error": etapa9_estado._NO_SE_PUDO_REVISAR}])
async def test_la_guia_nombra_al_boton_que_se_ve(monkeypatch: pytest.MonkeyPatch, checklist: Any) -> None:
    """El texto manda a tocar un botón: ese botón tiene que existir con ese nombre."""
    vista = guia_etapa9.vista_de_checklist(checklist, modo="asistido")

    with _dibujar(
        monkeypatch,
        lambda: guia_etapa9.crear_guia_antes_de_arrancar(
            vista, ayuda_del_modo="", on_revisar=lambda: None, on_usar_asistido=None
        ),
    ) as cliente:
        textos = [str(getattr(e, "content", "")) for e in cliente.elements.values()]

    (nombrado,) = set(re.findall(r"[Tt]ocá «(Revisar[^»]*)»|Probá «(Revisar[^»]*)»", "\n".join(textos)))
    assert "".join(nombrado) in textos


# ── El menú lateral ─────────────────────────────────────────────────────────────
def test_el_menu_no_esconde_secciones_en_una_ventana_baja() -> None:
    """Si no entra todo, scrollea el lateral entero: la navegación nunca se achica hasta desaparecer.

    Con ``flex:1`` y scroll propio, el menú absorbía toda la falta de alto: a 640 px no quedaba ninguna opción.
    """
    lateral = _STYLES.split("\n.sc-lateral {", 1)[1].split("}", 1)[0]
    nav = _STYLES.split("\n.sc-lateral-nav {", 1)[1].split("}", 1)[0]

    assert "overflow-y: auto" in lateral
    assert "flex: 1 0 auto" in nav
    assert "overflow" not in nav
    fuente = ast.unparse(_funciones()["_sidebar"])
    assert "sc-lateral-nav" in fuente and "overflow-y" not in fuente


# ── El foco de teclado ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("selector", [".sc-toggle .q-btn:focus-visible", ".q-btn.sky-mod-diagnose:focus-visible"])
def test_los_botones_de_quasar_muestran_el_foco(selector: str) -> None:
    """Quasar les pone ``no-outline`` con ``!important``: el anillo global no llega y hay que dibujarlo adentro."""
    reglas = [
        cuerpo
        for lista, cuerpo in re.findall(r"([^{}]+)\{([^{}]*)\}", _STYLES)
        if selector in {s.strip() for s in lista.split(",")}
    ]

    assert reglas and all("box-shadow: inset" in cuerpo for cuerpo in reglas)


# ── La hoja de estilos ──────────────────────────────────────────────────────────
def test_ninguna_regla_queda_atrapada_dentro_de_otra() -> None:
    """Una llave sin cerrar anida todo lo que sigue y el navegador lo ignora sin avisar.

    Pasó al integrar el tema Hielo y fuego: la última regla de esta sección quedó abierta, el tema entero dejó de
    aplicarse y los contratos, que buscan texto, seguían en verde.
    """
    sin_textos = re.sub(r"\"[^\"\n]*\"|'[^'\n]*'", "", _STYLES)
    contenedores: list[str] = []
    for previo, llave in re.findall(r"([^{};]*)([{};])", sin_textos):
        if llave == "{":
            assert all(c.startswith("@") for c in contenedores), (
                f"«{previo.strip()[:60]}» quedó dentro de {contenedores}"
            )
            contenedores.append(previo.strip())
        elif llave == "}":
            contenedores.pop()

    assert contenedores == []


def test_el_gris_que_no_llega_a_contraste_no_pinta_texto() -> None:
    """``#8a8270`` daba 4,1:1 sobre la placa de «Hielo y fuego»; el texto menor va en ``#a69d88``."""
    archivos = [a for a in _GUI.rglob("*") if a.suffix in {".py", ".css"}]
    assert archivos
    con_gris = [a.name for a in archivos if re.search(r"color:\s*#8a8270", a.read_text(encoding="utf-8"), re.I)]
    assert con_gris == []
