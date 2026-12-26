"""Los controles de la pantalla «Mods» responden al evento que manda el navegador (#1277).

El buscador no filtraba nada: leía ``e.value`` de un evento crudo de NiceGUI (``.on``), que solo trae
``e.args``, y el error quedaba en el registro. Con 0 mods en la lista no se notaba.

La propiedad: *ningún manejador conectado con ``.on`` lee ``.value`` del evento*. El valor llega en
``e.args`` o, con ``on_value_change``, en ``e.value``.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import pathlib
from collections.abc import Awaitable, Callable, Iterator

import pytest
from nicegui import Client, core, ui

from sky_claw.app.gui.views.mod_list import build_mod_list

GUI = pathlib.Path(__file__).resolve().parents[1] / "sky_claw" / "app" / "gui"
MODS = [
    {"name": "SkyUI", "enabled": True},
    {"name": "Lux Via", "enabled": True},
    {"name": "Ordinator", "enabled": False},
]


@contextlib.contextmanager
def _pantalla(
    monkeypatch: pytest.MonkeyPatch, *, on_toggle: Callable[[str, bool], Awaitable[None]] | None = None
) -> Iterator[Client]:
    monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
    with Client(ui.page("/mods"), request=None) as cliente:
        build_mod_list([dict(mod) for mod in MODS], on_toggle=on_toggle)
        yield cliente
    cliente.delete()


def _desde_el_navegador(control: ui.element, valor: object) -> None:
    """Entrega el cambio de valor como lo hace el websocket: a todos los que lo escuchan.

    NiceGUI lo llama ``update:value`` en el buscador y ``update:modelValue`` en el interruptor.
    """
    oyentes = [oyente for oyente in control._event_listeners.values() if oyente.type.startswith("update:")]
    assert oyentes
    for oyente in oyentes:
        control._handle_event({"listener_id": oyente.id, "args": valor})


def _buscador(cliente: Client) -> ui.input:
    (buscador,) = [e for e in cliente.elements.values() if isinstance(e, ui.input)]
    return buscador


def _buscar(cliente: Client, texto: str | None) -> None:
    _desde_el_navegador(_buscador(cliente), texto)


def _nombres(cliente: Client) -> list[str]:
    return [e.text for e in cliente.elements.values() if "sky-mod-name" in e.classes]


def _aviso_sin_filas(cliente: Client) -> str:
    (aviso,) = [e for e in cliente.elements.values() if "sky-modlist-empty" in e.classes]
    return aviso.text


async def test_escribir_en_el_buscador_filtra_y_borrarlo_devuelve_la_lista(monkeypatch: pytest.MonkeyPatch) -> None:
    with _pantalla(monkeypatch) as cliente:
        _buscar(cliente, "lux")
        assert _nombres(cliente) == ["Lux Via"]

        # Con «limpiar» o al vaciarlo, el navegador puede mandar ``None``.
        for vacio in ("", None):
            _buscar(cliente, "lux")
            _buscar(cliente, vacio)
            assert _nombres(cliente) == ["SkyUI", "Lux Via", "Ordinator"]


async def test_una_busqueda_sin_resultados_no_dice_que_no_hay_mods(monkeypatch: pytest.MonkeyPatch) -> None:
    with _pantalla(monkeypatch) as cliente:
        _buscar(cliente, "no existe")

        assert _nombres(cliente) == []
        assert "Ningún mod coincide" in _aviso_sin_filas(cliente)


async def test_el_buscador_espera_a_que_se_termine_de_escribir(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cada búsqueda redibuja la lista: con cientos de mods, una por tecla dejaba la app varios segundos atrás."""
    with _pantalla(monkeypatch) as cliente:
        assert int(_buscador(cliente).props["debounce"]) >= 200


async def test_el_interruptor_avisa_que_mod_y_a_que_estado(monkeypatch: pytest.MonkeyPatch) -> None:
    pedidos: list[tuple[str, bool]] = []

    async def on_toggle(nombre: str, encendido: bool) -> None:
        pedidos.append((nombre, encendido))

    with _pantalla(monkeypatch, on_toggle=on_toggle) as cliente:
        interruptores = [e for e in cliente.elements.values() if isinstance(e, ui.switch)]
        _desde_el_navegador(interruptores[1], False)
        _desde_el_navegador(interruptores[2], True)
        await asyncio.sleep(0)

    assert pedidos == [("Lux Via", False), ("Ordinator", True)]


def _manejadores_crudos_que_leen_value(fuente: str) -> list[int]:
    """Líneas de los ``x.on(evento, manejador)`` cuyo manejador (lambda o función del archivo) lee ``evento.value``."""
    arbol = ast.parse(fuente)
    funciones = {n.name: n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)}
    lineas = []
    for llamada in ast.walk(arbol):
        if not (
            isinstance(llamada, ast.Call) and isinstance(llamada.func, ast.Attribute) and llamada.func.attr == "on"
        ):
            continue
        for argumento in (*llamada.args[1:], *(k.value for k in llamada.keywords)):
            nombre = getattr(argumento, "id", None) or getattr(argumento, "attr", None)
            manejador = argumento if isinstance(argumento, ast.Lambda) else funciones.get(nombre or "")
            if manejador is None:
                continue
            parametros = {p.arg for p in manejador.args.args}
            if any(
                isinstance(n, ast.Attribute)
                and n.attr == "value"
                and isinstance(n.value, ast.Name)
                and n.value.id in parametros
                for n in ast.walk(manejador)
            ):
                lineas.append(llamada.lineno)
    return lineas


def test_ningun_manejador_crudo_de_la_gui_lee_value() -> None:
    hallados = {
        archivo.relative_to(GUI).as_posix(): lineas
        for archivo in GUI.rglob("*.py")
        if (lineas := _manejadores_crudos_que_leen_value(archivo.read_text(encoding="utf-8")))
    }
    assert hallados == {}


@pytest.mark.parametrize(
    ("fuente", "lineas"),
    [
        ("x.on('update:model-value', lambda e, n=1: f(n, e.value))", [1]),
        ("def f(e):\n  g(e.value)\nx.on('update:model-value', f)", [3]),
        ("class A:\n def f(self, e):\n  g(e.value)\n def b(self):\n  x.on('blur', handler=self.f)", [5]),
        ("x.on('update:model-value', lambda e: f(e.args))", []),
        ("x.on_value_change(lambda e: f(e.value))", []),
    ],
)
def test_el_detector_de_manejadores_crudos(fuente: str, lineas: list[int]) -> None:
    assert _manejadores_crudos_que_leen_value(fuente) == lineas
