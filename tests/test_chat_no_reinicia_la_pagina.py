"""P20 del rig MVP (10/12/2026): mandar un mensaje en el chat llevaba la página arriba de todo.

Causa: la clave ``is_loading`` (pensando / respondió) estaba suscripta a ``main_page.refresh``,
que reconstruye el shell entero y con él el contenedor que scrollea. La propiedad: *lo que
cambia con cada mensaje del chat solo repinta el panel del chat*, igual que el modal HITL,
el toast de rituales y los demás paneles con ``@ui.refreshable`` propio.

Anclas por AST (enumeran, no muestrean): el conjunto de claves del store que reconstruyen
la página entera queda congelado y no incluye ``is_loading``; el panel del asistente se
dibuja solo a través de su refreshable propio.
"""

from __future__ import annotations

import ast
import pathlib

RAIZ = pathlib.Path(__file__).resolve().parents[1]
GUI = RAIZ / "sky_claw" / "app" / "gui" / "sky_claw_gui.py"
FORGE = RAIZ / "sky_claw" / "app" / "gui" / "views" / "forge_dashboard.py"


def _suscripciones(arbol: ast.AST) -> list[tuple[str, str]]:
    """(clave, callback) de cada ``store.subscribe(<clave>, <callback>)`` con callback por atributo."""
    salida = []
    for nodo in ast.walk(arbol):
        if (
            isinstance(nodo, ast.Call)
            and isinstance(nodo.func, ast.Attribute)
            and nodo.func.attr == "subscribe"
            and len(nodo.args) == 2
        ):
            clave = ast.unparse(nodo.args[0])
            salida.append((clave, ast.unparse(nodo.args[1])))
    return salida


def test_is_loading_no_reconstruye_la_pagina_entera() -> None:
    subs = _suscripciones(ast.parse(GUI.read_text(encoding="utf-8")))
    assert ("'is_loading'", "main_page.refresh") not in subs
    assert ("'is_loading'", "_asistente_panel.refresh") in subs


def test_el_conjunto_de_claves_que_reconstruyen_la_pagina_esta_congelado() -> None:
    subs = _suscripciones(ast.parse(GUI.read_text(encoding="utf-8")))
    claves = {clave for clave, cb in subs if cb == "main_page.refresh"}
    # Agregar una clave acá reinicia el scroll y el input del chat cada vez que cambia:
    # si es de un panel, que tenga su @ui.refreshable propio.
    assert claves == {
        "_FIRST_RUN_KEY",
        "_RUNTIME_KEY",
        "'mods_list'",
        "'active_section'",
        "'mods_search_query'",
        "'conflicts_list'",
        "'pending_updates'",
        "'resolved_conflicts_list'",
        "'is_agent_connected'",
        "STORE_KEY_ENV",
    }


def test_el_asistente_solo_se_dibuja_desde_su_refreshable() -> None:
    arbol = ast.parse(FORGE.read_text(encoding="utf-8"))
    llamadores = set()
    for func in ast.walk(arbol):
        if isinstance(func, ast.FunctionDef):
            for nodo in ast.walk(func):
                if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == "_asistente":
                    llamadores.add(func.name)
    assert llamadores == {"_asistente_panel"}
