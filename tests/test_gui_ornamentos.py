"""Anclas de los ornamentos de la Forja del Draconato (placas biseladas, divisores, medallones).

La propiedad que se ancla: *el acabado solo es coherente si TODAS las superficies del mismo
rol participan*. Un modal, una cabecera de sección o una tarjeta que se queda con la receta
vieja no rompe nada funcional, pero deja la GUI con dos lenguajes, y es exactamente el
«hermano que nadie tocó» de AGENTS.md. Por eso los censos enumeran por AST y se congelan
por igualdad, en vez de muestrear un caso.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from sky_claw.app.gui import ornaments

_GUI_DIR = Path(__file__).resolve().parent.parent / "sky_claw" / "app" / "gui"
_STYLES = (_GUI_DIR / "styles.css").read_text(encoding="utf-8")
_FORGE = (_GUI_DIR / "views" / "forge_dashboard.py").read_text(encoding="utf-8")
_ARBOL = ast.parse(_FORGE)

#: Toda tarjeta de modal del shell: las 5 confirmaciones nacidas de
#: ``_dialogo_fuera_de_paneles`` + el overlay HITL. Congelado por igualdad.
_MODALES = frozenset(
    {
        "_open_cerrar_dialog",
        "_open_liberar_cuarentena_dialog",
        "_open_habilitar_orden_dialog",
        "_open_recuperar_orden_dialog",
        "_open_resolve_dialog",
        "_hitl_modal_panel",
    }
)

#: Cabeceras de sección «título + línea» (y el pie del sidebar): función → cantidad de divisores.
_DIVISORES = {
    "_sidebar": 1,
    "_rituales": 1,
    "_conflicts_screen": 1,
    "_resolved_section": 1,
    "_downloads_screen": 2,
}

#: Propiedades que la placa dibuja: un inline con cualquiera de ellas pisaría el bisel.
_PROPIEDADES_DE_LA_PLACA = frozenset(
    {"background", "background-color", "background-image", "border", "border-radius", "box-shadow"}
)


def _funciones() -> dict[str, ast.FunctionDef]:
    return {n.name: n for n in ast.walk(_ARBOL) if isinstance(n, ast.FunctionDef)}


def _llama_a(funcion: ast.FunctionDef, nombre: str) -> int:
    return sum(
        1 for n in ast.walk(funcion) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == nombre
    )


def _usa_nombre(funcion: ast.FunctionDef, nombre: str) -> bool:
    return any(isinstance(n, ast.Name) and n.id == nombre for n in ast.walk(funcion))


def _declaraciones(texto: str) -> set[str]:
    return {d.partition(":")[0].strip().lower() for d in texto.split(";") if ":" in d}


def test_todo_modal_usa_la_tarjeta_compartida() -> None:
    """Cada modal que abre ``_dialogo_fuera_de_paneles`` (y el overlay HITL) usa ``_TARJETA_MODAL``.

    Un sexto modal con su propio ``card`` copiado rompe por los dos lados: entra al conjunto de
    los que abren diálogo y no al de los que usan la tarjeta compartida.
    """
    # Arrange
    funciones = _funciones()

    # Act
    abren_dialogo = {n for n, f in funciones.items() if _llama_a(f, "_dialogo_fuera_de_paneles")}
    usan_tarjeta = {n for n, f in funciones.items() if _usa_nombre(f, "_TARJETA_MODAL")}

    # Assert
    assert abren_dialogo | {"_hitl_modal_panel"} == _MODALES
    assert usan_tarjeta == _MODALES


def _texto_de(arg: ast.expr, funcion: ast.FunctionDef) -> str:
    """Valor literal de un argumento de ``.style()``: constante, o variable asignada UNA vez a una constante."""
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    assert isinstance(arg, ast.Name), f"{funcion.name}: estilo de tarjeta de modal no verificable"
    valores = [
        n.value.value
        for n in ast.walk(funcion)
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == arg.id for t in n.targets)
        and isinstance(n.value, ast.Constant)
        and isinstance(n.value.value, str)
    ]
    assert len(valores) == 1, f"{funcion.name}: {arg.id} no es una única constante"
    return valores[0]


def test_la_tarjeta_de_modal_no_redibuja_la_placa_inline() -> None:
    """El estilo inline que acompaña a ``_TARJETA_MODAL`` sólo dimensiona: el fondo y el filo son de la placa."""
    # Arrange
    estilos: dict[str, str] = {}
    for nombre in _MODALES:
        funcion = _funciones()[nombre]
        for nodo in ast.walk(funcion):
            if not (isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute) and nodo.func.attr == "style"):
                continue
            receptor = nodo.func.value
            if (
                isinstance(receptor, ast.Call)
                and isinstance(receptor.func, ast.Attribute)
                and receptor.func.attr == "classes"
                and any(isinstance(a, ast.Name) and a.id == "_TARJETA_MODAL" for a in receptor.args)
            ):
                estilos[nombre] = _texto_de(nodo.args[0], funcion)

    # Act
    reintroducidas = {n: _declaraciones(e) & _PROPIEDADES_DE_LA_PLACA for n, e in estilos.items()}

    # Assert
    assert set(estilos) == _MODALES
    assert all(not r for r in reintroducidas.values()), reintroducidas


def test_cabeceras_de_seccion_usan_el_divisor_compartido() -> None:
    """Ninguna cabecera dibuja su línea degradé a mano: todas pasan por ``divisor_linea_html``."""
    # Arrange
    funciones = _funciones()

    # Act
    consumidores = {n: c for n, f in funciones.items() if (c := _llama_a(f, "divisor_linea_html"))}

    # Assert
    assert consumidores == _DIVISORES
    assert "flex:1; height:1px; background:linear-gradient(90deg" not in _FORGE


def test_placas_del_panel_congeladas() -> None:
    """Las superficies con placa biselada del Panel: KPIs y tarjetas de ritual (además de los modales)."""
    # Arrange
    funciones = _funciones()

    # Act
    con_placa = {
        n
        for n, f in funciones.items()
        if any(isinstance(c, ast.Constant) and isinstance(c.value, str) and "sc-placa" in c.value for c in ast.walk(f))
    }

    # Assert
    assert con_placa == {"_stats", "_ritual_card"}
    assert '_TARJETA_MODAL = "sc-placa sc-placa--modal"' in _FORGE


def test_receta_de_la_placa_en_styles() -> None:
    """La placa y su filo animable viven en styles.css; el marco interior copia el bisel (no un outline recto)."""
    assert "@property --sc-filo" in _STYLES
    for selector in (".sc-placa::before", ".sc-placa::after", ".sc-placa--modal", ".sc-cta-forja", ".sc-sidebar-pie"):
        assert re.search(rf"(?m)^{re.escape(selector)}[ ,{{]", _STYLES), f"falta {selector}"
    assert "outline-offset: -6px" not in _STYLES


def test_ornamentos_svg_decorativos_sin_ids_ni_animacion() -> None:
    """Cada ornamento es decorativo: oculto al lector de pantalla, sin capturar clicks, sin ids ni animación."""
    # Arrange
    muestras = {
        "medallon": ornaments.medallon_html("ᚠ", "#c8a86a", "1"),
        "divisor": ornaments.divisor_linea_html("rgba(200,168,106,.4)"),
    }

    # Act / Assert
    for nombre, html in muestras.items():
        assert 'aria-hidden="true"' in html, nombre
        assert "id=" not in html, nombre
        assert "animation" not in html, nombre
    assert "pointer-events:none" in muestras["medallon"]


def test_el_medallon_respeta_la_atenuacion_del_estado() -> None:
    """La atenuación de un ritual no listo va sólo al medallón (``deco_opacity``), como antes."""
    assert "opacity:.55" in ornaments.medallon_html("ᛊ", "#9c7a40", ".55")
    assert "ᛊ" in ornaments.medallon_html("ᛊ", "#9c7a40", ".55")


def test_el_filo_del_boton_de_ritual_sigue_al_estado() -> None:
    """La diagonal del bisel del botón de ritual usa el mismo color que su borde, en todos los estados."""
    from sky_claw.app.gui.views.forge_dashboard import _RITUAL_STATE_STYLE

    for estado, receta in _RITUAL_STATE_STYLE.items():
        borde = re.search(r"border-color:([^;]+);", receta["btn_style"])
        assert borde, estado
        assert ornaments.filo_de_boton(receta["btn_style"]) == f"--sc-btn-filo:{borde.group(1).strip()};"
