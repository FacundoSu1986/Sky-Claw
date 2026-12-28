"""Anclas de los ornamentos de la Forja del Draconato (placas, divisores, emblemas, medallones).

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

#: Toda tarjeta de modal del shell: las 5 confirmaciones nacidas de ``_dialogo_fuera_de_paneles``. Congelado
#: por igualdad. La solicitud HITL no es una de ellas: se dibuja en pergamino (``_edicto``), igual en su overlay
#: que en la Puerta de Descargas.
_MODALES = frozenset(
    {
        "_open_cerrar_dialog",
        "_open_documento_legal_dialog",
        "_open_liberar_cuarentena_dialog",
        "_open_habilitar_orden_dialog",
        "_open_recuperar_orden_dialog",
        "_open_resolve_dialog",
        "_open_restaurar_bodyslide_dialog",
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


def _regla(selector: str) -> str:
    """Declaraciones de todas las reglas de ``styles.css`` que nombran a ``selector``, solo o en una lista."""
    css = re.sub(r"/\*.*?\*/", "", _STYLES, flags=re.DOTALL)
    cuerpos = [
        cuerpo
        for lista, cuerpo in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
        if selector in {s.strip() for s in lista.split(",")}
    ]
    assert cuerpos, f"styles.css no tiene la regla {selector}"
    return "".join(cuerpos)


def test_todo_modal_usa_la_tarjeta_compartida() -> None:
    """Cada modal que abre ``_dialogo_fuera_de_paneles`` usa ``_TARJETA_MODAL``.

    Un sexto modal con su propio ``card`` copiado rompe por los dos lados: entra al conjunto de
    los que abren diálogo y no al de los que usan la tarjeta compartida.
    """
    # Arrange
    funciones = _funciones()

    # Act
    abren_dialogo = {n for n, f in funciones.items() if _llama_a(f, "_dialogo_fuera_de_paneles")}
    usan_tarjeta = {n for n, f in funciones.items() if _usa_nombre(f, "_TARJETA_MODAL")}

    # Assert
    assert abren_dialogo == _MODALES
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


def test_materiales_de_la_forja_congelados() -> None:
    """Cada superficie de la Forja es de metal o de pergamino, y se sabe cuál.

    El metal es lo que se opera (KPIs, cofre, rituales, listas, ajustes, avisos y modales); el pergamino, lo que
    se lee antes de decidir (la guía de DynDOLOD, lo que pasa con su corrida, por qué se cerró Skyrim
    y la solicitud de aprobación).
    """

    # Arrange
    def _que_nombran(clase: str) -> set[str]:
        return {
            nodo.name
            for modulo in (
                "views/forge_dashboard.py",
                "views/sections/cofre.py",
                "views/sections/crash_juego.py",
                "views/sections/guia_etapa9.py",
            )
            for nodo in ast.walk(ast.parse((_GUI_DIR / modulo).read_text(encoding="utf-8")))
            if isinstance(nodo, ast.FunctionDef)
            and any(isinstance(c, ast.Constant) and re.search(rf"{clase}\b", str(c.value)) for c in ast.walk(nodo))
        }

    # Act / Assert
    del_panel = {"_stats", "crear_tarjeta_cofre", "_ritual_card", "_orden_carga", "_asistente"}
    pantallas = {"_mods_screen", "_conflicts_screen", "_resolved_section", "_downloads_screen", "_settings_screen"}
    avisos = {
        "_ritual_feedback_panel",
        "_ritual_loot_result_panel",
        "_ritual_preflight_panel",
        "_parallax_diagnostico_panel",
        "_bodyslide_eleccion_panel",
    }
    assert _que_nombran("sc-placa") == del_panel | pantallas | avisos
    assert _que_nombran("sc-pergamino") == {
        "_etapa9_estado_panel",
        "crear_guia_antes_de_arrancar",
        "crear_informe_de_crash",
        "_edicto",
    }
    assert '_TARJETA_MODAL = "sc-placa sc-placa--modal"' in _FORGE


def test_receta_de_la_placa_en_styles() -> None:
    """La placa, su luz y su tono viven en styles.css; el cuerpo embutido copia el bisel (no un outline recto)."""
    for propiedad in ("--sc-luz", "--sc-tono", "--sc-calor"):
        assert re.search(rf"(?m)^@property {propiedad} \{{", _STYLES), f"falta registrar {propiedad}"
    for selector in (".sc-placa::before", ".sc-placa::after", ".sc-placa--modal", ".sc-cta-forja", ".sc-sidebar-pie"):
        assert re.search(rf"(?m)^{re.escape(selector)}[ ,{{]", _STYLES), f"falta {selector}"
    assert "outline-offset: -6px" not in _STYLES


#: Nombres ``sc-*`` que la GUI escribe y no son clases: el color que le quita el suyo a Quasar y un ``id``.
_NO_SON_CLASES = {"sc-tema", "sc-chat-mensajes"}


def _clases_que_escribe_la_gui() -> set[str]:
    """Todo nombre ``sc-*`` de los literales de la GUI, sin contar docstrings.

    Un f-string lo deja cortado (``f"sc-bar--{slug}"`` da ``sc-bar--``): ese prefijo vale por su familia.
    """
    escritas: set[str] = set()
    for modulo in sorted(_GUI_DIR.rglob("*.py")):
        arbol = ast.parse(modulo.read_text(encoding="utf-8"))
        docstrings = {id(n.value) for n in ast.walk(arbol) if isinstance(n, ast.Expr)}
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str) and id(nodo) not in docstrings:
                escritas |= set(re.findall(r"(?<![\w-])sc-[a-z0-9]+(?:-[a-z0-9]+)*(?:--[a-z0-9-]*)?", nodo.value))
    return escritas - _NO_SON_CLASES


def test_ninguna_clase_del_tema_queda_sin_regla_ni_sin_uso() -> None:
    """Las dos puntas de cada clase ``sc-*``: la que escribe la GUI tiene regla, y la que tiene regla se usa.

    Una clase mal escrita no falla en ningún lado: la pieza se dibuja sin estilo y sólo se nota mirándola.
    """
    # Arrange
    css = re.sub(r"/\*.*?\*/|url\(\"[^\"]*\"\)", "", _STYLES, flags=re.DOTALL)
    con_regla = set(re.findall(r"\.(sc-[a-z0-9]+(?:-[a-z0-9]+)*(?:--[a-z0-9-]+)?)", css))
    escritas = _clases_que_escribe_la_gui()
    prefijos = tuple(c for c in escritas if c.endswith("--"))

    # Act
    sin_regla = {c for c in escritas if c not in con_regla and not any(r.startswith(c) for r in con_regla)}
    sin_uso = {r for r in con_regla if r not in escritas and not r.startswith(prefijos)}

    # Assert
    assert not sin_regla, f"clases sin regla en styles.css: {sorted(sin_regla)}"
    assert not sin_uso, f"reglas de styles.css que nadie usa: {sorted(sin_uso)}"


def test_ornamentos_svg_decorativos_sin_ids_ni_animacion() -> None:
    """Cada ornamento es decorativo: oculto al lector de pantalla, sin capturar clicks, sin ids ni animación.

    Enumera el catálogo entero: el emblema 16 también entra acá sin que nadie se acuerde.
    """
    # Arrange
    muestras = {f"emblema {clave}": ornaments.emblema_html(clave, 47) for clave in ornaments.EMBLEMAS}
    muestras |= {f"medallón {clave}": ornaments.medallon_html(clave) for clave in ornaments.EMBLEMAS}
    muestras["divisor"] = ornaments.divisor_linea_html("rgba(200,168,106,.4)")

    # Act / Assert
    for nombre, html in muestras.items():
        assert 'aria-hidden="true"' in html, nombre
        assert not re.search(r"\bid=", html), nombre
        assert "animation" not in html and "<animate" not in html, nombre
    for selector in (".sc-emblema", ".sc-medallon"):
        assert "pointer-events: none;" in _regla(selector), selector


def test_cada_tarjeta_del_panel_tiene_su_emblema() -> None:
    """Un emblema por KPI, uno por ritual y los tres sueltos del Panel: ni falta, ni sobra, ni se repite.

    Un ritual nuevo sin dibujo rompe acá (y no con un ``KeyError`` al abrir el Panel), y un dibujo
    copiado a otra tarjeta también: la gracia del catálogo es que cada una cuente lo que hace.
    """
    from sky_claw.app.gui.views.forge_dashboard import _KPIS, _RITUALS

    # Arrange
    de_los_kpis = [k["emblema"] for k in _KPIS]
    de_los_rituales = [r["tool"] for r in _RITUALS]
    sueltos = ["cofre", "cuervo", "martillo"]

    # Act
    usados = de_los_kpis + de_los_rituales + sueltos

    # Assert
    assert len(set(usados)) == len(usados)
    assert set(ornaments.EMBLEMAS) == set(usados)
    assert len(set(ornaments.EMBLEMAS.values())) == len(ornaments.EMBLEMAS)


def test_los_emblemas_no_fijan_color_y_sus_tintas_estan_en_styles() -> None:
    """Un dibujo solo nombra tintas; el color sale de ``--sc-tono`` en styles.css.

    Es lo que permite que el mismo dibujo se vea normal, en hierro frío (sin instalar) o al rojo
    (corriendo). Una tinta sin regla se pintaría negra, y un ``fill`` a mano no seguiría al estado.
    """
    # Arrange
    pintadas = set(re.findall(r"(?m)^\.sc-emblema \.([a-z]{1,2}) \{[^}]*(?:fill|stroke): var\(--sc-tinta-", _STYLES))

    # Act / Assert
    for clave, dibujo in ornaments.EMBLEMAS.items():
        tintas = {c for grupo in re.findall(r'class="([^"]+)"', dibujo) for c in grupo.split()}
        assert tintas, clave
        assert tintas <= pintadas, f"{clave}: tintas sin regla en styles.css: {sorted(tintas - pintadas)}"
        for prohibido in ("fill=", "stroke=", "style=", "#", "url(", "<text", "<image"):
            assert prohibido not in dibujo, f"{clave}: {prohibido}"


def test_el_medallon_respeta_la_atenuacion_del_estado() -> None:
    """La atenuación de un ritual sin verificar va sólo al medallón (``deco_opacity``), nunca al texto."""
    html = ornaments.medallon_html("skse", ".55")

    assert "opacity:.55" in html
    assert ornaments.EMBLEMAS["skse"] in html


def test_el_filo_del_boton_de_ritual_sigue_al_estado() -> None:
    """La diagonal del bisel del botón de ritual usa el mismo color que su borde, en todos los estados."""
    from sky_claw.app.gui.views.forge_dashboard import _RITUAL_STATE_STYLE

    for estado, receta in _RITUAL_STATE_STYLE.items():
        borde = re.search(r"border-color:([^;]+);", receta["btn_style"])
        assert borde, estado
        assert ornaments.filo_de_boton(receta["btn_style"]) == f"--sc-btn-filo:{borde.group(1).strip()};"
