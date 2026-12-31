"""Ningún modal de la GUI nace dentro de un panel que se refresca (rig MVP 10/12, P22).

El modal de «Liberar cuarentena» se abría desde ``_etapa9_estado_panel``, que el timer refresca cada 2,5 s: el refresco
borraba el modal y se cerraba antes de poder escribir. La propiedad del mecanismo: *un modal sobrevive a los refrescos
sólo si nace fuera de todo* ``@ui.refreshable``. Por eso hay UN constructor (``_dialogo_fuera_de_paneles``, que lo crea
en el layout del cliente) y este test enumera todo ``ui.dialog(`` de la GUI: uno nuevo fuera del constructor rompe.
"""

from __future__ import annotations

import ast
import pathlib
from unittest.mock import MagicMock

import pytest

from sky_claw.app.gui.views import forge_dashboard as forja

_RAIZ_GUI = pathlib.Path(__file__).resolve().parents[1] / "sky_claw" / "app" / "gui"


def _sitios_que_crean_dialogos() -> set[tuple[str, str]]:
    sitios: set[tuple[str, str]] = set()
    for archivo in sorted(_RAIZ_GUI.rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for funcion in ast.walk(arbol):
            if not isinstance(funcion, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for nodo in ast.walk(funcion):
                if (
                    isinstance(nodo, ast.Call)
                    and isinstance(nodo.func, ast.Attribute)
                    and nodo.func.attr == "dialog"
                    and isinstance(nodo.func.value, ast.Name)
                    and nodo.func.value.id == "ui"
                ):
                    sitios.add((archivo.name, funcion.name))
    return sitios


def test_solo_el_constructor_crea_dialogos() -> None:
    assert _sitios_que_crean_dialogos() == {("forge_dashboard.py", "_dialogo_fuera_de_paneles")}


def test_el_constructor_crea_el_dialogo_en_el_layout_del_cliente() -> None:
    fuente = (_RAIZ_GUI / "views" / "forge_dashboard.py").read_text(encoding="utf-8")
    arbol = ast.parse(fuente)
    constructor = next(
        n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef) and n.name == "_dialogo_fuera_de_paneles"
    )
    texto = ast.unparse(constructor)
    assert "ui.context.client.layout" in texto
    assert "delete" in texto, "al cerrarse se borra: no se acumulan modales en el layout"


def test_los_modales_usan_el_constructor_y_le_dan_su_titulo() -> None:
    fuente = (_RAIZ_GUI / "views" / "forge_dashboard.py").read_text(encoding="utf-8")
    arbol = ast.parse(fuente)
    modales = {
        n.name: n
        for n in ast.walk(arbol)
        if isinstance(n, ast.FunctionDef) and n.name.startswith("_open_") and n.name.endswith("_dialog")
    }
    titulos = {
        nombre: [
            [ast.unparse(arg) for arg in nodo.args]
            for nodo in ast.walk(funcion)
            if isinstance(nodo, ast.Call) and ast.unparse(nodo.func) == "_dialogo_fuera_de_paneles"
        ]
        for nombre, funcion in modales.items()
    }
    assert titulos == {
        "_open_liberar_cuarentena_dialog": [["'Liberar cuarentena'"]],
        "_open_habilitar_orden_dialog": [["'Habilitar orden de carga'"]],
        "_open_recuperar_orden_dialog": [["'Recuperar orden de carga'"]],
        "_open_cerrar_dialog": [["traducir('nav.salir')"]],
        "_open_documento_legal_dialog": [["traducir('legal.' + documento)"]],
        "_open_resolve_dialog": [["'Resolver disputa'"]],
        "_open_restaurar_bodyslide_dialog": [["TEXTO_DEL_BOTON"]],
    }


def test_el_constructor_le_pone_nombre_accesible_al_modal(monkeypatch) -> None:
    """Sin nombre, un lector de pantalla anuncia «diálogo» y nada más. El título es obligatorio: no hay default."""
    ui = MagicMock()
    ui.dialog.return_value.props = {}
    monkeypatch.setattr(forja, "ui", ui)

    dialogo = forja._dialogo_fuera_de_paneles("Cerrar «Sky-Claw»")

    assert dialogo.props == {"aria-label": "Cerrar «Sky-Claw»"}
    with pytest.raises(TypeError):
        forja._dialogo_fuera_de_paneles()
