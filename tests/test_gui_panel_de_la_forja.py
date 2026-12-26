"""El Panel de la Forja, dibujado de verdad: el cartel que se enciende, las tarjetas y la guía.

Cada prueba dibuja la pieza en un ``Client`` de NiceGUI (sin servidor ni navegador) y mira lo que
quedó en la página. Dos propiedades:

* *El cartel y la grilla cuentan la misma corrida.* Los dos leen ``ritual_en_curso`` y se enteran por
  las mismas claves del store; si uno se quedara sin cablear, la forja se vería apagada mientras una
  tarjeta dice «EJECUTANDO…».
* *El botón de DynDOLOD y la guía «Antes de arrancar» salen de la misma vista.* La guía ya no vive
  dentro de la tarjeta: si cada una mirara el checklist por su lado, el botón podría frenarse por algo
  que la guía no explica.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import re
from collections.abc import Callable, Iterator
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from nicegui import Client, core, ui

from sky_claw.app.gui.controllers import ritual_runner as rr
from sky_claw.app.gui.controllers.cutover_controller import TOOL_KEY_CUTOVER
from sky_claw.app.gui.controllers.etapa9_estado import STORE_KEY_CHECKLIST_ETAPA9
from sky_claw.app.gui.state.reactive_store import get_store, reset_store_for_tests
from sky_claw.app.gui.views import forge_dashboard as fd
from sky_claw.app.gui.views.sections.guia_etapa9 import RECORDATORIO_DE_LA_VENTANA
from sky_claw.local.tools import dyndolod_guia as guia
from sky_claw.local.tools.dyndolod_guia import ChecklistDeEtapa9, Estado, IdPrecondicion

_GUI = Path(fd.__file__).resolve().parent.parent
_TITULO_DE_LA_GUIA = "ANTES DE ARRANCAR"


@pytest.fixture(autouse=True)
def _store_limpio() -> Iterator[None]:
    reset_store_for_tests()
    yield
    reset_store_for_tests()


@contextlib.contextmanager
def _dibujar(monkeypatch: pytest.MonkeyPatch, pintar: Callable[[], None]) -> Iterator[Client]:
    monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
    with Client(ui.page("/panel"), request=None) as cliente:
        pintar()
        yield cliente
    cliente.delete()


def _contenido(cliente: Client) -> str:
    """El HTML de cada pieza en el orden en que se dibujó, que acá es el de la página."""
    return "\n".join(str(getattr(e, "content", "")) for e in cliente.elements.values())


def _entorno(*instaladas: str) -> SimpleNamespace:
    return SimpleNamespace(has_tool=lambda clave: clave in instaladas)


def _tarjetas(cliente: Client) -> dict[str, ui.element]:
    """Clave del ritual → su tarjeta, en el orden de ``_RITUALS``."""
    tarjetas = [e for e in cliente.elements.values() if "sc-ritual" in e.classes]
    assert len(tarjetas) == len(fd._RITUALS)
    return {r["tool"]: tarjeta for r, tarjeta in zip(fd._RITUALS, tarjetas, strict=True)}


def _regla(css: str, selector: str) -> str:
    """El cuerpo de la primera regla de ``styles.css`` que es exactamente ``selector``."""
    return css.split(f"\n{selector} {{", 1)[1].split("}", 1)[0]


def _texto(elemento: ui.element) -> str:
    return "\n".join(str(getattr(e, "content", "")) for e in elemento.descendants(include_self=True))


def _boton(tarjeta: ui.element) -> ui.element:
    (boton,) = [e for e in tarjeta.descendants() if "sc-ritual-btn" in e.classes]
    return boton


# ── El cartel «ESTADO DE LA FORJA» ──────────────────────────────────────────────
@pytest.mark.parametrize("fase", [rr.FASE_EJECUTANDO, rr.FASE_INSTALANDO])
async def test_el_cartel_dice_que_hay_en_la_fragua_para_cada_ritual(monkeypatch: pytest.MonkeyPatch, fase: str) -> None:
    for ritual in fd._RITUALS:
        rr._marcar_en_curso(get_store(), ritual["tool"], fase)
        with _dibujar(monkeypatch, lambda: fd._fragua_panel(0)) as cliente:
            html = _contenido(cliente)

        assert "sc-fragua--trabajando" in html, ritual["tool"]
        assert "En la fragua" in html and ritual["tech"] in html, ritual["tool"]


@pytest.mark.parametrize("clave", [TOOL_KEY_CUTOVER, "cierre", ""])
async def test_si_corre_algo_que_no_es_un_ritual_el_cartel_arde_sin_inventar_un_nombre(
    monkeypatch: pytest.MonkeyPatch, clave: str
) -> None:
    rr._marcar_en_curso(get_store(), clave, rr.FASE_EJECUTANDO)
    with _dibujar(monkeypatch, lambda: fd._fragua_panel(0)) as cliente:
        html = _contenido(cliente)

    assert "sc-fragua--trabajando" in html
    assert "En la fragua" in html
    assert not [r["tech"] for r in fd._RITUALS if r["tech"] in html]


async def test_el_cartel_se_enciende_y_se_apaga_sin_redibujar_el_panel(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _hasta(cliente: Client, texto: str, *, esta: bool) -> None:
        """Un ``refresh`` de NiceGUI corre en una tarea aparte: cederle el loop hasta que se vea."""
        for _ in range(100):
            if (texto in _contenido(cliente)) is esta:
                return
            await asyncio.sleep(0)

    store = get_store()
    for clave in (rr.STORE_KEY_RITUAL_IN_FLIGHT, rr.STORE_KEY_RITUAL_EN_CURSO):
        store.subscribe(clave, fd._fragua_panel.refresh)

    with _dibujar(monkeypatch, lambda: fd._hero(128, 2, {})) as cliente:
        titulo = next(e for e in cliente.elements.values() if "SALVE, DOVAHKIIN" in str(getattr(e, "content", "")))
        assert "En la fragua" not in _contenido(cliente)

        rr._marcar_en_curso(store, "loot", rr.FASE_EJECUTANDO)
        await _hasta(cliente, "En la fragua", esta=True)
        assert "sc-fragua--trabajando" in _contenido(cliente)

        rr._liberar_en_curso(store)
        await _hasta(cliente, "En la fragua", esta=False)
        assert "sc-fragua--trabajando" not in _contenido(cliente)
        assert titulo.id in cliente.elements, "encender el cartel redibujó el hero entero"


def test_el_fuego_crece_con_el_estado_y_la_forja_estable_no_anima_nada_de_mas() -> None:
    """El calor dice la actividad: brasas quietas si todo está en orden, fuego entero si algo corre."""
    casos = {"estable": (0, None), "vigilante": (1, None), "en disputa": (5, None), "trabajando": (0, "LOOT")}
    dibujos = {nombre: fd._integridad_html(*caso) for nombre, caso in casos.items()}
    chispas = {nombre: html.count("sc-ember") for nombre, html in dibujos.items()}

    assert chispas["estable"] == 0 and "sc-fuego" not in dibujos["estable"]
    assert 0 < chispas["vigilante"] < chispas["en disputa"] < chispas["trabajando"] == len(fd._CHISPAS)
    assert all("sc-fuego" in dibujos[nombre] for nombre in ("vigilante", "en disputa", "trabajando"))


def test_el_calor_recorre_la_barra_sin_un_corte_a_la_vista() -> None:
    """La ola de ``scShimmer`` se repite: si no empalma consigo misma, un borde duro barre la barra."""
    css = (_GUI / "styles.css").read_text(encoding="utf-8")
    olas = re.findall(r"\.sc-bar--\w+ \{\s*background: linear-gradient\(90deg, (#\w+)(?:, #\w+)*, (#\w+)\);", css)
    assert len(olas) == len(fd._ESTADO_FORJA)
    assert all(principio == fin for principio, fin in olas), olas

    (desde, hasta) = re.findall(r"background-position: (-?\d+)% 0", css.split("@keyframes scShimmer", 1)[1])[:2]
    (numerador, divisor) = re.findall(
        r"background-size: calc\((\d+)% / ([\d.]+)\) 100%", _regla(css, ".sc-hierro-tramo")
    )[0]
    ancho = int(numerador) / 100 / float(divisor)
    recorrido = (int(hasta) - int(desde)) / 100 * (1 - ancho)
    assert recorrido / ancho == pytest.approx(round(recorrido / ancho)), "la vuelta no termina donde empieza la otra"


class _Animado(HTMLParser):
    """Junta las clases de todo lo que contiene a una pieza animada.

    ``scShimmer`` no cuenta: mueve un fondo, y eso se repinta dentro de su propia pieza.
    """

    def __init__(self) -> None:
        super().__init__()
        self._abiertas: list[list[str]] = []
        self.contenedores: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        atributos = dict(attrs)
        if re.search(r"animation:\s*(?!scShimmer)", atributos.get("style") or ""):
            self.contenedores.update(clase for clases in self._abiertas for clase in clases)
        self._abiertas.append((atributos.get("class") or "").split())

    def handle_endtag(self, tag: str) -> None:
        self._abiertas.pop()


async def test_nada_de_lo_que_se_mueve_cuelga_de_una_pieza_recortada(monkeypatch: pytest.MonkeyPatch) -> None:
    """Un ``clip-path`` recompone con máscara todo lo que tiene adentro en cada cuadro de la animación.

    Con el hero recortado entero, el Panel en reposo costaba el doble de trabajo gráfico. El corte va en
    las capas quietas y en los ``::before``/``::after``, que no arrastran a los hijos.
    """
    css = re.sub(r"/\*.*?\*/", "", (_GUI / "styles.css").read_text(encoding="utf-8"), flags=re.S)
    recortadas = {
        clase
        for selectores in re.findall(r"([^{}]+)\{[^{}]*\bclip-path:[^{}]*\}", css)
        for selector in selectores.split(",")
        if "::" not in selector
        for clase in re.findall(r"\.([\w-]+)", selector.split()[-1])
    }
    assert "sc-hero-fondo" in recortadas

    contenedores: set[str] = set()
    with _dibujar(monkeypatch, lambda: fd._hero(128, 6, {})) as cliente:
        for pieza in cliente.elements.values():
            lector = _Animado()
            lector.feed(str(getattr(pieza, "content", "")))
            if lector.contenedores:
                contenedores |= lector.contenedores | {c for padre in pieza.ancestors() for c in padre.classes}

    assert {"sc-hero", "sc-hero-vivo", "sc-fuego", "sc-chispas"} <= contenedores
    assert not contenedores & recortadas


def test_la_luz_de_la_fragua_termina_antes_de_las_esquinas_cortadas_del_hero() -> None:
    """El hero no recorta a sus hijos: en una ventana angosta, una luz más ancha que él asoma fuera del canto."""
    css = (_GUI / "styles.css").read_text(encoding="utf-8")
    (corte,) = re.findall(r"--sc-corte: (\d+)px", _regla(css, ".sc-hero::before"))
    luz = _regla(css, ".sc-hogar::before")
    margenes = re.findall(r"\bwidth: calc\(100cqi - (\d+)px\)", luz)
    assert len(margenes) == 1, "el ancho de la luz tiene que salir del ancho del hero"
    assert int(margenes[0]) >= 2 * int(corte)
    assert len(re.findall(r"mask: linear-gradient\(90deg, transparent, .+, transparent\);", luz)) == 2


def test_el_cartel_escapa_el_nombre_de_lo_que_corre() -> None:
    assert "<img" not in fd._integridad_html(0, "<img src=x>")


def _claves_que_despiertan(refrescable: str) -> set[str]:
    """Claves del store que ``sky_claw_gui`` suscribe a ``<refrescable>.refresh``, sueltas o en un ``for``."""
    arbol = ast.parse((_GUI / "sky_claw_gui.py").read_text(encoding="utf-8"))
    claves: set[str] = set()

    def _recorrer(nodo: ast.AST, bucles: dict[str, list[str]]) -> None:
        if isinstance(nodo, ast.For) and isinstance(nodo.target, ast.Name) and isinstance(nodo.iter, ast.Tuple):
            bucles = {**bucles, nodo.target.id: [e.id for e in nodo.iter.elts if isinstance(e, ast.Name)]}
        if (
            isinstance(nodo, ast.Call)
            and isinstance(nodo.func, ast.Attribute)
            and nodo.func.attr == "subscribe"
            and len(nodo.args) == 2
            and ast.unparse(nodo.args[1]) == f"{refrescable}.refresh"
        ):
            clave = nodo.args[0]
            claves.update(bucles.get(clave.id, [clave.id]) if isinstance(clave, ast.Name) else [ast.unparse(clave)])
        for hijo in ast.iter_child_nodes(nodo):
            _recorrer(hijo, bucles)

    _recorrer(arbol, {})
    return claves


def test_el_cartel_y_la_grilla_se_enteran_de_la_corrida_por_las_mismas_claves() -> None:
    en_curso = {"STORE_KEY_RITUAL_IN_FLIGHT", "STORE_KEY_RITUAL_EN_CURSO"}

    assert _claves_que_despiertan("_fragua_panel") == en_curso
    assert en_curso <= _claves_que_despiertan("_rituales")


# ── Las tarjetas ────────────────────────────────────────────────────────────────
async def test_las_tarjetas_kpi_muestran_su_dato(monkeypatch: pytest.MonkeyPatch) -> None:
    with _dibujar(monkeypatch, lambda: fd._stats(128, 7, 2, 84.26)) as cliente:
        html = _contenido(cliente)

    cifras = re.findall(r'sc-kpi-rotulo">([^<]+)<.*?sc-kpi-cifra">([^<]+)<', html)
    assert cifras == [("MODS ACTIVOS", "128"), ("PENDIENTES", "7"), ("CONFLICTOS", "2"), ("ESPACIO", "84.3")]


async def test_cada_tarjeta_muestra_su_estado_y_el_metal_lo_acompana(monkeypatch: pytest.MonkeyPatch) -> None:
    """Corriendo está al rojo, sin instalar es hierro frío y el resto lleva su tono. El texto lo dice siempre."""
    get_store().set(fd.STORE_KEY_ENV, _entorno("loot", "xedit"))
    rr._marcar_en_curso(get_store(), "loot", rr.FASE_EJECUTANDO)

    with _dibujar(monkeypatch, lambda: fd._rituales({})) as cliente:
        tarjetas = _tarjetas(cliente)
        textos = {clave: _texto(tarjeta) for clave, tarjeta in tarjetas.items()}
        clases = {clave: set(tarjeta.classes) for clave, tarjeta in tarjetas.items()}
        tonos = {clave: tarjeta.style.get("--sc-tono") for clave, tarjeta in tarjetas.items()}

    assert "EJECUTANDO…" in textos["loot"] and "Disponible" not in textos["loot"]
    assert "Disponible" in textos["xedit"]
    sin_instalar = [r for r in fd._RITUALS if r["tool"] not in ("loot", "xedit")]
    for ritual in sin_instalar:
        assert "No instalado" in textos[ritual["tool"]], ritual["tool"]
        assert "sc-ritual--frio" in clases[ritual["tool"]], ritual["tool"]
    assert {clave for clave, c in clases.items() if "sc-ritual--al-rojo" in c} == {"loot"}
    assert "sc-ritual--frio" not in clases["loot"] | clases["xedit"]
    # El tono propio va inline y le ganaría a la clase: sólo lo escribe la tarjeta que no está ni fría ni al rojo.
    propio = next(r["tone"] for r in fd._RITUALS if r["tool"] == "xedit")
    assert {clave: tono for clave, tono in tonos.items() if tono} == {"xedit": propio}


# ── La guía «Antes de arrancar» ─────────────────────────────────────────────────
def _checklist(*resultados: Any) -> dict[str, Any]:
    return ChecklistDeEtapa9(resultados=resultados).to_dict()


async def test_la_guia_se_lee_debajo_de_la_grilla(monkeypatch: pytest.MonkeyPatch) -> None:
    get_store().set(fd.STORE_KEY_ENV, _entorno("dyndolod"))

    with _dibujar(monkeypatch, lambda: fd._rituales({})) as cliente:
        html = _contenido(cliente)
        dentro_de_una_tarjeta = [c for c, t in _tarjetas(cliente).items() if _TITULO_DE_LA_GUIA in _texto(t)]

    assert html.count(_TITULO_DE_LA_GUIA) == 1
    assert dentro_de_una_tarjeta == []
    assert html.index(_TITULO_DE_LA_GUIA) > max(html.index(r["desc"]) for r in fd._RITUALS)
    assert RECORDATORIO_DE_LA_VENTANA in html
    assert fd._AYUDA_DEL_MODO["asistido"] in html


@pytest.mark.parametrize("entorno", [None, _entorno("loot")], ids=["sin_escanear", "sin_dyndolod"])
async def test_sin_un_dyndolod_para_correr_no_hay_guia_ni_selector_de_modo(
    monkeypatch: pytest.MonkeyPatch, entorno: object
) -> None:
    get_store().set(fd.STORE_KEY_ENV, entorno)

    with _dibujar(monkeypatch, lambda: fd._rituales({})) as cliente:
        assert _TITULO_DE_LA_GUIA not in _contenido(cliente)
        assert not [e for e in cliente.elements.values() if isinstance(e, ui.toggle)]


async def test_un_bloqueante_frena_el_boton_y_la_guia_dice_cual(monkeypatch: pytest.MonkeyPatch) -> None:
    bloqueante = guia.resultado(
        IdPrecondicion.HERRAMIENTAS_FUERA_DEL_JUEGO, Estado.FALLA, detalle=r"C:\Skyrim\DynDOLOD"
    )
    checklist = _checklist(bloqueante)
    (item,) = checklist["items"]
    get_store().set(fd.STORE_KEY_ENV, _entorno("loot", "dyndolod"))
    get_store().set(STORE_KEY_CHECKLIST_ETAPA9, checklist)

    with _dibujar(monkeypatch, lambda: fd._rituales({})) as cliente:
        tarjetas = _tarjetas(cliente)
        frenado, libre = _boton(tarjetas["dyndolod"]), _boton(tarjetas["loot"])

        assert "disabled" in frenado.props and "Primero arreglá lo que falta" in _texto(frenado)
        assert "disabled" not in libre.props
        assert item["titulo"] in _contenido(cliente)
        assert item["titulo"] not in _texto(tarjetas["dyndolod"])
