"""Anclas de contrato del tema «Forja del Dovahkiin» (quick wins de la auditoría).

Cada aserción protege UN fix de diseño que ya ocurrió una vez y rompía en
silencio (ningún gate lo veía): textos ilegibles, scrollbar nativa gris, emojis
que se renderizan con la pila de color del SO, un h1 que pedía un peso que la
fuente declaraba no tener, una atenuación de estado que se llevaba puesto el
contraste del texto, un foco global que imponía geometría a Quasar/NiceGUI y una
intervención universal de movimiento reducido que congelaba indicadores ajenos
al tema. La convención del repo para este tipo de regla es el test
ancla que ENUMERA la familia completa (ver AGENTS.md y test_pyinstaller.py):
si un refactor futuro pisa cualquiera de estas cuerdas, el test se rompe en CI
y no en la cara del usuario.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

import nicegui

_GUI_DIR = Path(__file__).resolve().parent.parent / "sky_claw" / "app" / "gui"
_STYLES = (_GUI_DIR / "styles.css").read_text(encoding="utf-8")
_FONTS = (_GUI_DIR / "assets" / "fonts" / "fonts.css").read_text(encoding="utf-8")
_FORGE = (_GUI_DIR / "views" / "forge_dashboard.py").read_text(encoding="utf-8")
# TODAS las hojas de estilo del GUI, por glob: todas entran UNLAYERED (styles.css
# vía ``ui.add_css``, fonts.css vía ``<link>`` en ``gui_helpers``), así que todas
# compiten igual contra el reset con capa de Quasar. Enumerar, no nombrar a mano:
# una hoja nueva queda cubierta por el ancla de choques sin tocar el test.
_HOJAS_DE_ESTILO = sorted(_GUI_DIR.rglob("*.css"))

# Fuente REAL contra la que compite styles.css en la cascada: el reset con
# !important de Quasar y la declaración de capas del template, leídos del paquete
# nicegui INSTALADO (no de una copia congelada acá). styles.css se inyecta
# unlayered vía ``ui.add_css`` (``addStyle`` → ``<style>`` plano); Quasar importa
# ``quasar.important.prod.css`` dentro de ``layer(quasar_importants)``. Para
# declaraciones !important, una capa SIEMPRE le gana a lo unlayered — de ahí el
# bug de foco. Si nicegui reestructura sus capas, estas anclas obligan a
# re-verificar el mecanismo en vez de seguir verdes sobre una premisa muerta.
_NICEGUI_DIR = Path(nicegui.__file__).resolve().parent
_QUASAR_IMPORTANT = (_NICEGUI_DIR / "static" / "quasar.important.prod.css").read_text(encoding="utf-8")
_INDEX_HTML = (_NICEGUI_DIR / "templates" / "index.html").read_text(encoding="utf-8")


def _funciones_que_usan_sc_scroll() -> set[str]:
    """Devuelve los nombres de las funciones del shell que aplican ``sc-scroll``.

    Búsqueda por AST sobre ``.classes("sc-scroll")``: si alguien quita la clase
    de un contenedor, el conjunto cambia y el ancla lo detecta — verificar solo
    que la regla CSS EXISTE no protege sus consumidores (revisión Codex #522).
    """
    usos: set[str] = set()

    class _Buscador(ast.NodeVisitor):
        def __init__(self) -> None:
            self._pila: list[str] = []

        def _con_pila(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            self._pila.append(node.name)
            self.generic_visit(node)
            self._pila.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._con_pila(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._con_pila(node)

        def visit_Call(self, node: ast.Call) -> None:
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "classes"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
                and "sc-scroll" in node.args[0].value
            ):
                usos.add(self._pila[-1] if self._pila else "<módulo>")
            self.generic_visit(node)

    _Buscador().visit(ast.parse(_FORGE))
    return usos


def test_sc_scroll_tiene_scrollbar_tallada_y_fallback_estandar() -> None:
    """Scrollbar del shell: receta webkit tallada + propiedades estándar
    (``scrollbar-width``/``scrollbar-color``) para Firefox — el shell puede
    abrirse en un navegador externo además del webview Chromium de NiceGUI."""
    assert ".sc-scroll::-webkit-scrollbar-thumb" in _STYLES
    inicio = _STYLES.index(".sc-scroll {")
    bloque_base = _STYLES[inicio : _STYLES.index("}", inicio)]
    assert "scrollbar-width: thin" in bloque_base
    assert "scrollbar-color" in bloque_base


def test_sc_scroll_enumera_todos_sus_consumidores() -> None:
    """Los 4 contenedores scrolleables del shell (contenido principal, Orden de
    Carga, chat, texto legal) deben seguir usando la clase: quien quite una, vuelve a la
    scrollbar nativa gris. Enumeración exhaustiva, no muestreo."""
    assert _funciones_que_usan_sc_scroll() == {
        "render_forge_dashboard",
        "_orden_carga",
        "_asistente",
        "_open_documento_legal_dialog",
    }


def test_cinzel_ambas_caras_declaran_hasta_900() -> None:
    """El h1 del hero pide ``font-weight:900``; la variable font de Cinzel lo
    cubre (400–900), pero declarar 400–700 lo clampaba a 700. Hay exactamente
    DOS @font-face de Cinzel (latin / latin-ext) y ambas deben cubrir hasta 900
    — verificar solo una ocurrencia dejaría la otra cara fuera de control."""
    caras = [bloque for bloque in _FONTS.split("@font-face") if "font-family: 'Cinzel'" in bloque]
    assert len(caras) == 2
    assert all("font-weight: 400 900;" in cara for cara in caras)


def test_focus_visible_foca_sin_imponer_geometria_global() -> None:
    """El foco de teclado global sigue existiendo (outline dorado + offset) y NO
    impone geometría: el ``border-radius: 3px`` en la regla global pisaba la
    forma propia de pills y botones redondos de Quasar/NiceGUI. La estética del
    Forge no viaja en la regla de accesibilidad: cada componente conserva su
    forma y el outline la sigue (revisión #522)."""
    selector = ':is(button, a, input, [role="button"], [tabindex]):focus-visible'
    assert selector in _STYLES, "el foco de teclado global desapareció"
    inicio = _STYLES.index(selector)
    regla = _STYLES[inicio : _STYLES.index("}", inicio)]
    assert "outline:" in regla, "el foco visible debe seguir siendo un outline"
    assert "outline-offset" in regla
    assert "border-radius" not in regla, "la regla global no puede imponer geometría"


def _sin_comentarios(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def _orden_de_capas() -> list[str]:
    """El orden de capas declarado por el template de nicegui.

    Para declaraciones !important el orden se INVIERTE: gana la capa declarada
    ANTES. El fix de foco vive en ``@layer theme`` justamente porque ``theme`` se
    declara antes que ``quasar_importants`` (donde entra el reset de Quasar).
    """
    m = re.search(r"@layer\s+([A-Za-z0-9_,\s]*quasar_importants[A-Za-z0-9_,\s]*);", _INDEX_HTML)
    assert m, "no está la declaración de orden de capas de nicegui: la premisa del contrato cambió"
    return [c.strip() for c in m.group(1).split(",")]


def _reset_important_de_quasar() -> dict[frozenset[str], set[str]]:
    """Mapea, por CONJUNTO de clases .q-* requeridas en el selector, qué
    propiedades resetea Quasar con !important.

    La clave es un ``frozenset`` (no una clase suelta) para respetar los
    modificadores: ``.q-field--square .q-field__control{border-radius:0!important}``
    sólo choca con una regla nuestra que TAMBIÉN tenga ``q-field--square``. Sin
    esto, el ancla marcaría como muerta la geometría del wizard, que está viva
    porque sus campos no son ``--square``.
    """
    reset: dict[frozenset[str], set[str]] = {}
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", _sin_comentarios(_QUASAR_IMPORTANT)):
        props = {d.split(":", 1)[0].strip().lower() for d in m.group(2).split(";") if ":" in d and "!important" in d}
        if not props:
            continue
        for parte in m.group(1).split(","):
            clases = frozenset(re.findall(r"\.(q-[A-Za-z0-9_-]+)", parte))
            if clases:
                reset.setdefault(clases, set()).update(props)
    return reset


def _bloque_de_capa(nombre: str) -> str | None:
    """Devuelve el contenido de ``@layer <nombre> { ... }`` en styles.css (con
    conteo de llaves), o ``None`` si no existe."""
    marcador = f"@layer {nombre} {{"
    if marcador not in _STYLES:
        return None
    inicio = _STYLES.index(marcador)
    profundidad = 0
    for i in range(_STYLES.index("{", inicio), len(_STYLES)):
        if _STYLES[i] == "{":
            profundidad += 1
        elif _STYLES[i] == "}":
            profundidad -= 1
            if profundidad == 0:
                return _STYLES[inicio : i + 1]
    return None


def _reglas_de_bloque(bloque: str) -> list[tuple[str, str, bool]]:
    """Ternas ``(selectores, cuerpo, condicional)`` de TODAS las reglas dentro de
    ``bloque`` (el texto completo de ``@layer theme { ... }``), sobre CSS sin
    comentarios y con conteo de llaves.

    ``selectores`` es el texto crudo previo a ``{`` (puede ser una lista separada
    por comas); ``cuerpo`` es lo entre ``{`` y su ``}``. Un at-rule anidado
    (``@media``, ``@supports``...) se recorre hacia adentro y marca sus reglas
    como ``condicional=True``: aplican sólo bajo esa condición, así que no pueden
    sostener un contrato incondicional. El wrapper de la capa se descarta.
    """
    css = _sin_comentarios(bloque)
    css = css[css.index("{") + 1 : css.rindex("}")]

    def recorrer(texto: str, condicional: bool) -> list[tuple[str, str, bool]]:
        reglas: list[tuple[str, str, bool]] = []
        cursor = 0
        while (abre := texto.find("{", cursor)) != -1:
            profundidad = 0
            for cierra in range(abre, len(texto)):
                if texto[cierra] == "{":
                    profundidad += 1
                elif texto[cierra] == "}":
                    profundidad -= 1
                    if profundidad == 0:
                        break
            else:
                raise AssertionError("llaves desbalanceadas en el bloque de capa")
            prelude = texto[cursor:abre].strip()
            contenido = texto[abre + 1 : cierra]
            if prelude.startswith("@"):
                reglas.extend(recorrer(contenido, True))
            else:
                reglas.append((prelude, contenido, condicional))
            cursor = cierra + 1
        return reglas

    return recorrer(css, False)


def _reglas_que_declaran_selector(bloque: str, selector: str) -> list[tuple[str, bool]]:
    """Pares ``(cuerpo, condicional)`` de CADA regla de ``bloque`` que declara
    ``selector`` como uno de sus selectores independientes.

    La lista separada por comas se parte y se compara por igualdad exacta tras
    ``strip`` (``.a:focus-visible, .b:focus-visible { ... }`` declara ambos).
    Devuelve todas, no la primera: dos reglas con el mismo selector, capa y
    especificidad se resuelven por orden de fuente, y muestrear sólo la primera
    deja pasar una posterior que anula el contrato.
    """
    return [
        (cuerpo, condicional)
        for selectores, cuerpo, condicional in _reglas_de_bloque(bloque)
        if selector in [parte.strip() for parte in selectores.split(",")]
    ]


def _pisas_important_unlayered_sobre_quasar(css: str) -> list[tuple[str, str, frozenset[str]]]:
    """Declaraciones !important UNLAYERED de una hoja de estilo cuyo selector toca
    una clase .q-*. Las de dentro de ``@layer {...}`` quedan EXCLUIDAS por
    construcción: layered le gana a unlayered para !important, así que no compiten
    en la dimensión peligrosa."""
    css = _sin_comentarios(css)
    # Quitar los bloques @layer completos (balanceando llaves).
    limpio: list[str] = []
    i = 0
    while i < len(css):
        if re.match(r"@layer\s+[A-Za-z0-9_-]+\s*\{", css[i:]):
            j = i + css[i:].index("{")
            profundidad = 0
            while j < len(css):
                if css[j] == "{":
                    profundidad += 1
                elif css[j] == "}":
                    profundidad -= 1
                    if profundidad == 0:
                        j += 1
                        break
                j += 1
            i = j
            continue
        limpio.append(css[i])
        i += 1
    css = "".join(limpio)

    pisas: list[tuple[str, str, frozenset[str]]] = []
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        sel = m.group(1).strip()
        clases = frozenset(re.findall(r"\.(q-[A-Za-z0-9_-]+)", sel))
        if not clases:
            continue
        for d in m.group(2).split(";"):
            d = d.strip()
            if ":" in d and "!important" in d:
                pisas.append((sel, d.split(":", 1)[0].strip().lower(), clases))
    return pisas


def test_reset_de_quasar_y_capas_son_la_premisa_del_foco() -> None:
    """Premisa del contrato de foco, verificada contra el nicegui INSTALADO.

    Tres cosas tienen que seguir siendo ciertas para que el fix ``@layer theme``
    funcione; si una cae, el mecanismo cambió y hay que re-derivarlo:

    1. Quasar borra el outline de sus inputs con !important
       (``.q-field__native,.q-field__input{outline:0!important}``).
    2. El template declara ``theme`` ANTES que ``quasar_importants`` (para
       !important gana la capa más temprana).
    3. El reset de Quasar entra en ``layer(quasar_importants)``.
    """
    reset = _reset_important_de_quasar()
    assert "outline" in reset.get(frozenset({"q-field__native"}), set())
    assert "outline" in reset.get(frozenset({"q-field__input"}), set())

    capas = _orden_de_capas()
    assert {"theme", "quasar_importants"} <= set(capas)
    assert capas.index("theme") < capas.index("quasar_importants"), (
        "theme dejó de declararse antes que quasar_importants: @layer theme ya no "
        "le gana al reset de Quasar para !important"
    )
    assert 'quasar.important.prod.css") layer(quasar_importants)' in _INDEX_HTML


def test_foco_de_inputs_gana_por_capa_theme_no_por_important_unlayered() -> None:
    """El outline de foco de los inputs de Quasar SÓLO se gana declarándolo en una
    capa más temprana que ``quasar_importants``.

    La pisa unlayered con !important —lo que hacía antes styles.css— es letra
    muerta: para declaraciones !important, CUALQUIER capa le gana a lo unlayered,
    así que el reset ``outline:0!important`` de Quasar (en ``quasar_importants``)
    tapaba la pisa y Tab en los ``ui.input`` borderless del shell (búsqueda del
    header, chat) no mostraba foco (WCAG 2.4.7). Verificado en Chromium real:
    unlayered !important → ``outline: none``; ``@layer theme`` !important →
    ``outline: 2px solid``. El !important sigue siendo necesario dentro de la
    capa: una declaración normal jamás vence a un !important, esté donde esté.

    El ancla acopla cada selector a SU regla: las declaraciones se exigen en el
    cuerpo de la regla que declara el selector dentro de ``@layer theme``, no en
    cualquier parte de la capa. Una regla ajena con las mismas declaraciones NO
    salva a la regla de foco si ésta las perdió (revisión #631).
    """
    bloque = _bloque_de_capa("theme")
    assert bloque is not None, "el fix de foco debe vivir dentro de @layer theme { ... }"
    for clase in _SELECTORES_DE_FOCO:
        assert _violaciones_de_foco(bloque, clase) == [], f"{clase}: {_violaciones_de_foco(bloque, clase)}"


_SELECTORES_DE_FOCO = (".q-field__native:focus-visible", ".q-field__input:focus-visible")
_OUTLINE_DORADO = r"2px solid var\(--sky-gold-bright\)\s*!important"


def _ultima_declaracion(cuerpo: str, propiedad: str) -> str | None:
    """Valor de la ÚLTIMA declaración de ``propiedad`` en ``cuerpo`` (la que gana
    dentro de una regla cuando se repite), o ``None`` si no se declara. Compara el
    nombre de propiedad exacto: ``outline`` no matchea ``outline-offset``."""
    valor = None
    for declaracion in cuerpo.split(";"):
        nombre, separador, resto = declaracion.partition(":")
        if separador and nombre.strip().lower() == propiedad:
            valor = resto.strip()
    return valor


def _violaciones_de_foco(bloque: str, selector: str) -> list[str]:
    """Violaciones del contrato de foco de ``selector`` dentro de ``bloque``.

    Enumera TODAS las reglas de la capa que declaran el selector (no la primera):
    exige exactamente una —con el mismo selector, capa y especificidad gana la
    última por orden de fuente, así que una segunda regla podría anular el
    outline sin que el ancla lo viera— e incondicional —una regla bajo
    ``@media``/``@supports`` no sostiene el foco fuera de esa condición, donde el
    reset de Quasar vuelve a ganar—. Lista vacía = contrato cumplido.
    """
    reglas = _reglas_que_declaran_selector(bloque, selector)
    if not reglas:
        return ["no está declarado en @layer theme"]
    if len(reglas) > 1:
        return [f"declarado en {len(reglas)} reglas; debe ser exactamente una (gana la última por orden)"]
    cuerpo, condicional = reglas[0]
    violaciones = []
    if condicional:
        violaciones.append("su regla está bajo un at-rule condicional (@media/@supports)")
    outline = _ultima_declaracion(cuerpo, "outline")
    if outline is None or not re.fullmatch(_OUTLINE_DORADO, outline):
        violaciones.append("su regla perdió el outline dorado !important")
    if _ultima_declaracion(cuerpo, "outline-offset") is None:
        violaciones.append("su regla perdió outline-offset")
    return violaciones


_REGLA_DE_FOCO_OK = (
    ".q-field__native:focus-visible,\n"
    ".q-field__input:focus-visible {\n"
    "    outline: 2px solid var(--sky-gold-bright) !important;\n"
    "    outline-offset: 2px !important;\n"
    "}\n"
)


def _capa(*reglas: str) -> str:
    return "@layer theme {\n" + "".join(reglas) + "}"


def test_ancla_de_foco_acepta_la_regla_sana_en_lista_de_selectores() -> None:
    """Control positivo: la forma real (lista por comas, una regla) cumple."""
    for clase in _SELECTORES_DE_FOCO:
        assert _violaciones_de_foco(_capa(_REGLA_DE_FOCO_OK), clase) == []


def test_ancla_de_foco_no_se_satisface_con_una_regla_ajena_en_la_capa() -> None:
    """RED-proof del acoplamiento selector→regla (revisión #631): la regla de foco
    PERDIÓ las declaraciones pero una regla ajena de la capa sí las tiene."""
    bloque = _capa(
        ".q-field__native:focus-visible,\n.q-field__input:focus-visible { color: red; }\n"
        ".regla-ajena:focus-visible {\n"
        "    outline: 2px solid var(--sky-gold-bright) !important;\n"
        "    outline-offset: 2px !important;\n"
        "}\n"
    )
    for clase in _SELECTORES_DE_FOCO:
        assert _violaciones_de_foco(bloque, clase) == [
            "su regla perdió el outline dorado !important",
            "su regla perdió outline-offset",
        ]


def test_ancla_de_foco_rechaza_la_regla_bajo_at_rule_condicional() -> None:
    """RED-proof (revisión de #730): mover la regla de foco bajo ``@media`` la deja
    sin efecto fuera de la condición; el ancla no puede darla por incondicional."""
    for at_rule in ("@media (min-width: 600px)", "@supports (outline: 1px solid red)"):
        bloque = _capa(at_rule + " {\n" + _REGLA_DE_FOCO_OK + "}\n")
        for clase in _SELECTORES_DE_FOCO:
            assert _violaciones_de_foco(bloque, clase) == [
                "su regla está bajo un at-rule condicional (@media/@supports)"
            ]


def test_ancla_de_foco_rechaza_un_selector_declarado_dos_veces() -> None:
    """RED-proof (revisión de #730): una regla posterior con el mismo selector, capa
    y especificidad gana por orden de fuente. El ancla enumera todas las reglas
    del selector y exige exactamente una, no muestrea la primera."""
    anula = ".q-field__native:focus-visible { outline: 0 !important; }\n"
    for orden in ((_REGLA_DE_FOCO_OK, anula), (anula, _REGLA_DE_FOCO_OK)):
        violaciones = _violaciones_de_foco(_capa(*orden), ".q-field__native:focus-visible")
        assert len(violaciones) == 1 and "2 reglas" in violaciones[0]
    # el hermano que sólo aparece en la lista por comas sigue sano
    assert _violaciones_de_foco(_capa(_REGLA_DE_FOCO_OK, anula), ".q-field__input:focus-visible") == []


def test_ancla_de_foco_evalua_la_ultima_declaracion_de_outline_de_la_regla() -> None:
    """RED-proof (revisión de #730): dentro de UNA regla, ``outline`` repetido se
    resuelve por orden de fuente. El dorado seguido de ``outline: 0 !important``
    anula el foco aunque el dorado esté presente; el orden inverso lo conserva."""
    anula_despues = (
        ".q-field__native:focus-visible,\n.q-field__input:focus-visible {\n"
        "    outline: 2px solid var(--sky-gold-bright) !important;\n"
        "    outline-offset: 2px !important;\n"
        "    outline: 0 !important;\n"
        "}\n"
    )
    dorado_despues = (
        ".q-field__native:focus-visible,\n.q-field__input:focus-visible {\n"
        "    outline: 0 !important;\n"
        "    outline: 2px solid var(--sky-gold-bright) !important;\n"
        "    outline-offset: 2px !important;\n"
        "}\n"
    )
    for clase in _SELECTORES_DE_FOCO:
        assert _violaciones_de_foco(_capa(anula_despues), clase) == ["su regla perdió el outline dorado !important"]
        assert _violaciones_de_foco(_capa(dorado_despues), clase) == []


def test_ancla_de_foco_falla_si_el_selector_desaparece_de_la_capa() -> None:
    for clase in _SELECTORES_DE_FOCO:
        assert _violaciones_de_foco(_capa(".otro { color: red; }\n"), clase) == ["no está declarado en @layer theme"]


def test_ninguna_pisa_important_unlayered_la_tapa_quasar_en_silencio() -> None:
    """Ancla ENUMERANTE (no muestreo): recorre TODA declaración !important
    UNLAYERED de styles.css cuyo selector toque una clase .q-* y la cruza con el
    reset !important real de Quasar (leído del paquete nicegui). Un choque en la
    misma clase+propiedad se pierde en silencio, porque para !important una capa
    (``quasar_importants``) siempre le gana a lo unlayered — es exactamente el bug
    del foco.

    Qué rompe esto mañana: si alguien agrega otra pisa unlayered sobre una
    propiedad que Quasar resetea (p. ej. ``.q-btn ... opacity !important``), este
    test se pone rojo y lo obliga a decidir — mover la regla a ``@layer theme`` o
    documentar por qué es una exención consciente. Las reglas dentro de ``@layer``
    están exentas por construcción (layered gana a unlayered). El modelo de choque
    respeta los modificadores de Quasar: su reset de ``border-radius`` exige
    ``.q-field--square``, así que la geometría del wizard (sin esa clase) NO se
    marca como muerta.

    La familia son TODAS las hojas de estilo del GUI (``_HOJAS_DE_ESTILO``), no
    sólo styles.css: fonts.css también entra unlayered, así que una pisa muerta
    ahí se perdería igual. Un ancla que leyera sólo styles.css muestrearía 1 de 2.
    """
    nombres = {hoja.relative_to(_GUI_DIR).as_posix() for hoja in _HOJAS_DE_ESTILO}
    # Anti-vacuidad: si el glob no encuentra nada (p. ej. se movió el directorio),
    # el ancla pasaría en verde sin haber mirado una sola regla.
    assert "styles.css" in nombres, f"el glob de hojas de estilo no encontró styles.css: {sorted(nombres)}"

    reset = _reset_important_de_quasar()
    ofensores = [
        (hoja.relative_to(_GUI_DIR).as_posix(), sel, prop, tuple(sorted(requeridas)))
        for hoja in _HOJAS_DE_ESTILO
        for sel, prop, clases in _pisas_important_unlayered_sobre_quasar(hoja.read_text(encoding="utf-8"))
        for requeridas, props in reset.items()
        if requeridas <= clases and prop in props
    ]
    assert ofensores == [], (
        "pisas !important unlayered que Quasar tapa en la cascada de capas "
        f"(moverlas a @layer theme o documentar la exención): {ofensores}"
    )


# Familia animada del tema, congelada por nombre (secciones 13/14 de styles.css
# y emisiones inline del shell). Enumerar la familia completa —no muestrear— es
# lo que hace que una animación nueva sin política de movimiento reducido rompa
# el test en CI (AGENTS.md: anclar con enumeración, no con ejemplos).
#
# Animaciones aplicadas por reglas del stylesheet: sólo el tramo en curso de la
# pantalla de carga (§17). Cualquier `animation:` nueva en styles.css rompe el
# ancla hasta que reciba su política de movimiento reducido.
_ANIMACIONES_POR_CLASE_CSS: dict[str, set[str]] = {"scPulse": {".sc-arranque-tramo--actual"}}

_ANIMACIONES_INLINE: dict[str, str] = {
    # keyframes emitidos por forge_dashboard.py en estilos inline → clase
    # marcadora que debe viajar en la MISMA línea del HTML emitido:
    # sc-deco — queda estática sin ambigüedad (el estado lo siguen dando el
    # color/etiqueta/texto); sc-ember — se apaga del todo, porque sin animación
    # las brasas quedarían como puntos fijos en vez de fundirse.
    "scAurora": "sc-deco",
    "scPulse": "sc-deco",
    "scShimmer": "sc-deco",
    "scBlink": "sc-deco",
    "scEmber": "sc-ember",
}

_KEYFRAMES_SIN_USO: set[str] = {"scSpin", "scFade"}  # declarados en styles.css, aún sin consumo


def _keyframes_declarados() -> set[str]:
    return set(re.findall(r"@keyframes\s+([A-Za-z][A-Za-z0-9-]*)", _STYLES))


def _bloque_reduced_motion() -> str:
    """Texto del bloque ``@media (prefers-reduced-motion: reduce)`` con balance
    de llaves: contiene reglas anidadas, un ``index("}")`` simple se cortaría
    en la primera."""
    inicio = _STYLES.index("@media (prefers-reduced-motion: reduce)")
    profundidad = 0
    for i in range(_STYLES.index("{", inicio), len(_STYLES)):
        if _STYLES[i] == "{":
            profundidad += 1
        elif _STYLES[i] == "}":
            profundidad -= 1
            if profundidad == 0:
                return _STYLES[inicio : i + 1]
    raise AssertionError("@media prefers-reduced-motion sin cerrar")


def test_reduced_motion_dirigido_a_las_decorativas_del_tema() -> None:
    """Política de movimiento reducido ENUMERADA, no universal (revisión #522).

    Congela cuatro cosas: (1) la familia EXACTA de keyframes del tema — uno
    nuevo obliga a decidir su política; (2) cada keyframe aplicado por el
    stylesheet viaja con su selector dentro del bloque @media; (3) cada
    ``animation:scX`` inline del shell viaja con su clase marcadora, y la
    marcadora está en la política; (4) el bloque no vuelve al selector
    universal ``*, *::before, *::after``, que congelaba también spinners e
    indicadores de carga de Quasar/NiceGUI.
    """
    bloque = _bloque_reduced_motion()

    # (1) La familia declarada es exacta y conocida.
    familia = set(_ANIMACIONES_POR_CLASE_CSS) | set(_ANIMACIONES_INLINE) | _KEYFRAMES_SIN_USO
    assert _keyframes_declarados() == familia

    # (2) Aplicados por el stylesheet: nombres y selectores exactos (fuera del
    # bloque @media y sin comentarios CSS), y cada selector dentro de la política.
    inicio_bloque = _STYLES.index("@media (prefers-reduced-motion: reduce)")
    fuera = _STYLES[:inicio_bloque] + _STYLES[inicio_bloque + len(bloque) :]
    fuera = re.sub(r"/\*.*?\*/", "", fuera, flags=re.DOTALL)
    uso_css: dict[str, set[str]] = {}
    for coincidencia in re.finditer(r"([^{}]+)\{[^{}]*?animation:\s*([A-Za-z][\w-]*)", fuera):
        for sel in coincidencia.group(1).strip().split(","):
            uso_css.setdefault(coincidencia.group(2), set()).add(sel.strip())
    assert uso_css == _ANIMACIONES_POR_CLASE_CSS, f"uso de animaciones en el stylesheet cambió: {uso_css}"
    for nombre, selectores in _ANIMACIONES_POR_CLASE_CSS.items():
        for sel in selectores:
            # Con ``!important``: la regla normal puede estar más abajo y, con la misma especificidad, ganaría.
            apagada = rf"{re.escape(sel)}\s*\{{[^}}]*animation:\s*none\s*!important"
            assert re.search(apagada, bloque), f"{nombre} ({sel}) sigue moviéndose con movimiento reducido"

    # (3) Aplicados inline por el shell: conjunto exacto de nombres; cada línea
    # emisora viaja con su marcadora y la marcadora está en la política.
    inline_encontrados = set(re.findall(r"animation:\s*([A-Za-z][\w-]*)", _FORGE))
    assert inline_encontrados == set(_ANIMACIONES_INLINE), (
        f"animaciones inline del shell cambiaron: {inline_encontrados}"
    )
    for nombre, marcador in _ANIMACIONES_INLINE.items():
        # regex con \s*: un reformateo del inline ("animation: scX") no debe
        # tumbar el ancla — la clase marcadora sobrevive a la re-emisión.
        lineas = [linea for linea in _FORGE.splitlines() if re.search(rf"animation:\s*{nombre}\b", linea)]
        assert lineas, f"{nombre} dejó de emitirse; actualizar la familia"
        for linea in lineas:
            assert marcador in linea, f"{nombre} inline sin clase marcadora {marcador}"
        assert f".{marcador}" in bloque

    # (3b) Los keyframes sin uso deben seguir siéndolo: consumirlos obliga a
    # sumarlos a la política antes.
    for nombre in _KEYFRAMES_SIN_USO:
        assert not re.search(rf"animation:\s*{nombre}\b", _STYLES)
        assert not re.search(rf"animation:\s*{nombre}\b", _FORGE)

    # (4) Sin selector universal dentro del bloque.
    cuerpo = bloque[bloque.index("{") + 1 :]
    for fragmento in cuerpo.split("}"):
        if "{" not in fragmento:
            continue
        selector = fragmento.split("{")[0]
        for token in selector.split(","):
            base = token.strip().split("::")[0].strip()
            assert base != "*", f"selector universal en reduced-motion: {token!r}"


# Codepoints con Emoji_Presentation=Yes (emoji-data.txt) que caerían dentro de
# los rangos permitidos: esos rectángulos tomarían la pila de color del SO por
# defecto, que es justo lo que el contrato prohíbe (revisión Codex #522). Las
# flechas 0x2194–0x2199 son Emoji=Yes pero texto por defecto → no se excluyen.
_EMOJI_PRESENTACION_DEFECTO = frozenset(range(0x25FB, 0x25FF))  # ◻ ◼ ◽ ◾


def _glifo_permitido(cp: int) -> bool:
    """Clases de glifos no-ASCII que el shell Forge tiene derecho a usar.

    Exhaustivo por bloque, no por lista negra de caracteres: cualquier glifo
    nuevo fuera de estas clases hace fallar el inventario y obliga a decidir
    conscientemente si entra al alfabeto del tema.
    """
    if cp in _EMOJI_PRESENTACION_DEFECTO:
        return False
    if cp < 0x80:
        return True  # ASCII
    if 0x00A1 <= cp <= 0x024F:
        return True  # Español y tipografía latina: acentos, ñ, «», ·, ¿¡, ×
    if 0x16A0 <= cp <= 0x16FF:
        return True  # Rúnico — el alfabeto del tema
    if 0x2010 <= cp <= 0x2027:
        return True  # Puntuación general: — …
    if 0x2190 <= cp <= 0x21FF:
        return True  # Flechas: ↑ → ↓
    if 0x2500 <= cp <= 0x25FF:
        return True  # Box drawing (divisores de comentarios) y rombo de estado ◆
    return cp == 0x2713  # Checkmark semántico de disputas resueltas


def test_shell_forge_inventario_de_glifos_congelado() -> None:
    """El shell no usa emojis: se reemplazaron por los SVG de ``icons.py``
    (stroke ``currentColor``) porque el emoji se renderiza con la pila de color
    del SO y rompe la ilusión diegética.

    La verificación es EXHAUSTIVA, no un muestreo de caracteres (revisión
    CodeRabbit #522): todo carácter no-ASCII del archivo debe caer en una clase
    permitida de ``_glifo_permitido``. Los bloques U+2600–U+27BF —el reservorio
    de emojis (⚔ U+2694, ⚙ U+2699, ⚠ U+26A0) y de los selectores de variación
    U+FE0F— quedan prohibidos por construcción, igual que el plano
    multilingüe U+1F300+. No aplica a Telegram/logs, donde el emoji es nativo
    del canal.
    """
    intrusos = sorted({c for c in _FORGE if not _glifo_permitido(ord(c))})
    assert not intrusos, "glifos fuera del alfabeto del tema en forge_dashboard.py: " + ", ".join(
        f"U+{ord(c):04X} {c!r}" for c in intrusos
    )
    # Y los reemplazos existen de verdad en el registro de iconos.
    icons = (_GUI_DIR / "icons.py").read_text(encoding="utf-8")
    assert '_ICON_SHIELD_CHECK = """<svg' in icons
    assert '_ICON_SWORDS = """<svg' in icons
    assert '_ICON_LOCK = """<svg' in icons
    assert '_ICON_UNLOCK = """<svg' in icons


def test_rituales_atenuan_decoracion_nunca_el_texto() -> None:
    """Las tarjetas de los estados no-listos (``missing``/``unknown``) solo
    atenúan lo decorativo — el medallón vía ``deco_opacity`` y la placa vía
    ``metal``, que la enfría cambiándole el tono. Un ``opacity`` global en la
    tarjeta tambaleaba también el texto: #8a8270 con opacity .62 componía
    ~2.5:1 contra el fondo, por debajo de WCAG AA (revisión Codex #522).

    Cobertura de los cuatro estados: available / present_unverified / missing /
    unknown.
    """
    from sky_claw.app.gui.views.forge_dashboard import _RITUAL_STATE_STYLE

    assert set(_RITUAL_STATE_STYLE) == {"available", "present_unverified", "missing", "unknown"}
    for estado, estilo in _RITUAL_STATE_STYLE.items():
        assert "opacity" not in estilo, f"{estado}: opacity global en la tarjeta (ataca al texto)"
        assert float(estilo["deco_opacity"]) <= 1.0
    # Sólo lo que no está instalado se ve frío, y enfriar es cambiar el tono: ninguna
    # declaración que la placa le pasaría a su texto.
    assert {estado: estilo["metal"] for estado, estilo in _RITUAL_STATE_STYLE.items() if estilo["metal"]} == {
        "missing": "sc-ritual--frio"
    }
    assert set(_declaraciones((_regla_css(".sc-ritual--frio"),))) == {"--sc-tono"}


# ── Limpieza de la isla pre-Forge (C3/A3 del roadmap GUI) ────────────────────

#: Archivos que se eliminaron porque SOLO los alcanzaba el render muerto del
#: viejo home (``render_dashboard_page_content``/secciones legacy). Si reaparece
#: cualquiera, el ancla se rompe a propósito — reintroducir el viejo shell
#: significaba (de hecho) dos shells con dos paletas conviviendo.
_MODULOS_LEGACY_ELIMINADOS = (
    "views/layout/__init__.py",
    "views/layout/header.py",
    "views/layout/sidebar.py",
    "views/sections/stats_section.py",
    "views/sections/features_section.py",
    "views/sections/mods_preview.py",
    "views/sections/cta_section.py",
    "views/components/chat_bubble.py",
    "views/components/feature_card.py",
    "views/components/mod_item.py",
    "views/components/stat_card.py",
)


def test_modulos_legacy_eliminados_no_reaparecen() -> None:
    """La isla pre-Forge quedó vacía: ninguno de los módulos borrados puede
    reaparecer (ningún recreador silencioso de importlib ni copy accidental).

    Las rutas se resuelven contra ``_GUI_DIR`` (que ya es ``app/gui``) — el bug
    original duplicaba el prefijo ``views/views/`` y el ancla siempre pasaba en
    falso positivo (encontrado por Codex/Copilot en #572)."""
    for rel in _MODULOS_LEGACY_ELIMINADOS:
        assert not (_GUI_DIR / rel).exists(), f"módulo legacy reintroducido: {rel}"


def test_superficie_publica_de_views_es_la_fachada_forja() -> None:
    """El paquete ``views`` solo exporta ``render_dashboard`` (la fachada que
    sky_claw_gui.py consume: delega en ``render_forge_dashboard``). Si vuelve un
    create_* sin emisores en el Forge, el ancla lo detecta."""
    import sky_claw.app.gui.views as views_pkg

    assert views_pkg.__all__ == ["render_dashboard"]


def test_medievalsharp_fuera_del_bundle() -> None:
    """MedievalSharp se retiró (A3): estaba empaquetada y nunca aplicada — 61 KB
    de peso muerto en el exe. La que no puede reaparecer es la REGLA
    ``font-family: 'MedievalSharp'`` (en cualquier forma: comillas simples,
    dobles o sin comillas — el regex se evalúa sobre el CSS SIN comentarios, así
    que el propio comentario documental del retiro no lo dispara) y los woff2."""
    css_sin_comentarios = re.sub(r"/\*.*?\*/", "", _FONTS, flags=re.DOTALL)
    # re.IGNORECASE: los nombres de font-family son case-insensitive en CSS —
    # "medievalsharp" minúscula restauraría la familia sin romper el ancla
    # (revisión CodeRabbit #572).
    assert not re.search(
        r"font-family\s*:\s*['\"]?MedievalSharp['\"]?",
        css_sin_comentarios,
        flags=re.IGNORECASE,
    ), "regla font-family MedievalSharp reintroducida"
    fonts_dir = _GUI_DIR / "assets" / "fonts"
    remanentes = sorted(p.name for p in fonts_dir.iterdir() if p.name.lower().startswith("medievalsharp"))
    assert remanentes == [], f"woff2 de MedievalSharp residuales: {remanentes}"


def _fuentes_gui() -> dict[str, str]:
    """Mapa ``ruta relativa a app/gui`` → fuente, para los censos por AST."""
    return {
        str(p.relative_to(_GUI_DIR)).replace("\\", "/"): p.read_text(encoding="utf-8")
        for p in sorted(_GUI_DIR.rglob("*.py"))
    }


#: Nombre de la fábrica del emblema de la marca y del módulo que la define: el censo los
#: resuelve también por alias (import renombrado, llamada por atributo, alias por asignación).
#: El emblema era el ojo del dragón en SVG; desde la Forja del Draconato es la imagen
#: ``assets/emblema_draconato.webp`` (origen declarado en THIRD_PARTY_NOTICES.md).
_FABRICA_DRAGON_EYE = "_icon_emblema"
_MODULO_ICONOS = "sky_claw.app.gui.icons"


def _raiz_de(expr: ast.expr) -> ast.expr:
    """Desciende la cadena ``a.b.c`` hasta el ``Name`` raíz."""
    while isinstance(expr, ast.Attribute):
        expr = expr.value
    return expr


def _referencias_a_la_fabrica(arbol: ast.Module) -> tuple[set[str], set[str]]:
    """Nombres locales que pueden llamar a la fábrica, con sus alias resueltos.

    Devuelve ``(directos, modulos)``: ``directos`` son locales ligados a la
    FUNCIÓN (``from ...icons import _icon_emblema [as X]``) y ``modulos`` los
    ligados al MÓDULO ``icons`` (``import ...icons [as X]`` / ``from ... import
    icons``) para las llamadas por atributo (``X._icon_emblema(...)``). Las
    asignaciones simples (``f = _icon_emblema``) se propagan a punto fijo:
    un consumidor no puede esquivar el censo renombrando la fábrica — la misma
    trampa de alias de los barridos AST por nombre exacto.
    """
    directos: set[str] = set()
    modulos: set[str] = set()
    asignaciones: list[tuple[str, ast.expr]] = []

    for node in ast.walk(arbol):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == _FABRICA_DRAGON_EYE:
                    directos.add(alias.asname or alias.name)
                elif alias.name == "icons":
                    modulos.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == _MODULO_ICONOS:
                    modulos.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            asignaciones.append((node.targets[0].id, node.value))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            asignaciones.append((node.target.id, node.value))

    cambio = True
    while cambio:
        cambio = False
        for destino, valor in asignaciones:
            if destino in directos or destino in modulos:
                continue
            raiz = _raiz_de(valor) if isinstance(valor, ast.Attribute) else None
            es_directo = (isinstance(valor, ast.Name) and valor.id in directos) or (
                isinstance(valor, ast.Attribute)
                and valor.attr == _FABRICA_DRAGON_EYE
                and isinstance(raiz, ast.Name)
                and raiz.id in modulos
            )
            if es_directo:
                directos.add(destino)
                cambio = True
            elif isinstance(valor, ast.Name) and valor.id in modulos:
                modulos.add(destino)
                cambio = True
    return directos, modulos


def _llamadas_a_la_fabrica(src: str) -> list[str]:
    """Tamaños (``tamano``) de TODAS las llamadas a la fábrica del emblema, como texto.

    Reconoce nombre directo, alias de import, llamada por atributo al módulo
    (``icons._icon_emblema``) y alias por asignación. Una llamada sin
    ``tamano`` o con un valor no literal también se lista (centinela) para que
    el censo falle en vez de ignorarla.
    """
    arbol = ast.parse(src)
    directos, modulos = _referencias_a_la_fabrica(arbol)
    ids: list[str] = []
    for node in ast.walk(arbol):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name):
            es_fabrica = func.id in directos
        elif isinstance(func, ast.Attribute) and func.attr == _FABRICA_DRAGON_EYE:
            raiz = _raiz_de(func.value)
            es_fabrica = isinstance(raiz, ast.Name) and raiz.id in modulos
        else:
            es_fabrica = False
        if not es_fabrica:
            continue
        encontro_tamano = False
        for kw in node.keywords:
            if kw.arg != "tamano":
                continue
            encontro_tamano = True
            if isinstance(kw.value, ast.Constant) and type(kw.value.value) is int:
                ids.append(str(kw.value.value))
            else:
                ids.append("<tamano no constante>")
        if not encontro_tamano:
            ids.append("<sin tamano>")
    return ids


#: Formas sintácticas por las que un consumidor puede llamar a la fábrica, con
#: la salida esperada del censo. Cada forma sin resolver es un consumidor que
#: queda fuera de ``_CONSUMIDORES_DRAGON_EYE`` y, por lo tanto, de la
#: comprobación de colisiones: import aliaseado, atributo de módulo, alias
#: normal, alias anotado y las llamadas que el censo no puede congelar
#: (``tamano`` no constante o ausente) viajan como centinelas fail-closed.
_CASOS_DEL_CENSO_DE_LLAMADAS: dict[str, tuple[str, list[str]]] = {
    "nombre_directo": (
        "from sky_claw.app.gui.icons import _icon_emblema\n_icon_emblema(tamano=46)\n",
        ["46"],
    ),
    "import_aliaseado": (
        "from sky_claw.app.gui.icons import _icon_emblema as emb\nemb(tamano=46)\n",
        ["46"],
    ),
    "atributo_de_modulo": (
        "from sky_claw.app.gui import icons as ic\nic._icon_emblema(tamano=46)\n",
        ["46"],
    ),
    "alias_por_asignacion": (
        "from sky_claw.app.gui.icons import _icon_emblema\nemb = _icon_emblema\nemb(tamano=46)\n",
        ["46"],
    ),
    "alias_anotado": (
        "from sky_claw.app.gui.icons import _icon_emblema\nemb: Callable[..., str] = _icon_emblema\nemb(tamano=46)\n",
        ["46"],
    ),
    "tamano_no_constante": (
        "from sky_claw.app.gui.icons import _icon_emblema\nlado = 46\n_icon_emblema(tamano=lado)\n",
        ["<tamano no constante>"],
    ),
    "sin_tamano": (
        "from sky_claw.app.gui.icons import _icon_emblema\n_icon_emblema()\n",
        ["<sin tamano>"],
    ),
}


def test_censo_del_emblema_reconoce_todas_las_formas_de_llamada() -> None:
    """Enumera la familia sintáctica que el censo del emblema debe resolver.

    El defecto de fondo era de enumeración: cada forma no contemplada dejaba a
    un consumidor fuera del inventario (y de la comprobación de colisiones). Si
    el helper deja de resolver una de estas formas, este test rompe — no se
    agrega un caso suelto por cada hermana que aparezca.
    """
    for forma, (src, esperado) in _CASOS_DEL_CENSO_DE_LLAMADAS.items():
        assert _llamadas_a_la_fabrica(src) == esperado, f"forma no reconocida por el censo: {forma}"


#: Única fuente de verdad de test para la familia de consumidores del emblema
#: D4: ``ruta relativa a app/gui`` → tamaño en px. El censo AST congela que los
#: call sites reales sean exactamente este mapa (una llamada por archivo). Un
#: consumidor nuevo entra agregándolo una sola vez acá.
_CONSUMIDORES_DRAGON_EYE: dict[str, str] = {
    "views/forge_dashboard.py": "100",
    "views/sections/arranque.py": "112",
    "setup_wizard.py": "46",
}

_RUTA_EMBLEMA = "/assets/emblema_draconato.webp"


def test_emblema_dragon_unico_y_compartido() -> None:
    """D4: la marca es UN recurso (``_icon_emblema`` en icons.py) en los tres
    lugares donde aparece: la pantalla de arranque, el sidebar del shell y la
    cabecera del wizard.

    Verificación por introspección AST, no por texto (revisiones #579): los
    imports huérfanos no cuentan — se enumeran las LLAMADAS reales a la fábrica
    en CUALQUIER forma (nombre, alias de import, atributo, alias por asignación)
    y sus tamaños congelados contra ``_CONSUMIDORES_DRAGON_EYE``. La ruta del
    emblema vive en un solo lugar del árbol: una copia pegada en otro archivo
    sería una segunda marca que nadie actualizaría.
    """
    fuentes = _fuentes_gui()

    # (1) La ruta del emblema vive exactamente una vez en TODO el árbol gui.
    total = sum(src.count(_RUTA_EMBLEMA) for src in fuentes.values())
    assert total == 1, f"copias de la ruta del emblema fuera del registro: {total}"

    # (2) Consumidores REALES de la fábrica con sus tamaños congelados.
    llamadas: dict[str, list[str]] = {}
    for rel, src in fuentes.items():
        tamanos = _llamadas_a_la_fabrica(src)
        if tamanos:
            llamadas[rel] = tamanos
    esperado = {rel: [tamano] for rel, tamano in _CONSUMIDORES_DRAGON_EYE.items()}
    assert llamadas == esperado, f"consumidores/tamaños del emblema cambiaron: {llamadas}"


def test_emblema_es_decorativo_empaquetado_y_sin_ids() -> None:
    """Cada instancia del emblema es una imagen decorativa del paquete.

    El nombre «SKY·CLAW» sigue siendo texto HTML: la imagen va con ``alt=""`` y
    ``aria-hidden`` para que el lector de pantalla no la anuncie dos veces. Sin
    ``id``: el wizard es overlay sobre el dashboard y dos instancias conviven en
    el mismo DOM. El archivo existe en ``assets/`` (que PyInstaller empaqueta
    entero), así que el .exe congelado no muestra una imagen rota.
    """
    from sky_claw.app.gui.icons import _icon_emblema

    assert (_GUI_DIR / "assets" / _RUTA_EMBLEMA.removeprefix("/assets/")).is_file()
    for consumidor, tamano in _CONSUMIDORES_DRAGON_EYE.items():
        html = _icon_emblema(tamano=int(tamano))
        assert re.fullmatch(r"<img [^<>]*>", html), f"{consumidor}: el emblema no es una sola <img>: {html}"
        assert f'src="{_RUTA_EMBLEMA}"' in html
        assert 'alt=""' in html and 'aria-hidden="true"' in html
        assert f'width="{tamano}"' in html and f'height="{tamano}"' in html
        assert "id=" not in html


#: Registro vivo de iconos, congelado por igualdad literal (censo por AST sobre
#: los Assign de nivel superior de icons.py). La purga de las 12 constantes
#: legacy del wizard no estaba anclada: reintroducirlas sin consumidor pasaba en
#: verde (revisión Codex #579).
_REGISTRO_ICONOS_VIVO = frozenset(
    {
        "_ICON_ROCKET",
        "_ICON_SHIELD_CHECK",
        "_ICON_SWORDS",
        "_ICON_LOCK",
        "_ICON_UNLOCK",
        "_ICON_ETAPA_LISTA",
        "_ICON_ETAPA_EN_CURSO",
        "_ICON_ETAPA_PENDIENTE",
        "_ICON_ALERTA",
        "_ICON_EMBLEMA_SRC",
    }
)


def test_registro_iconos_congelado_y_sin_muertos() -> None:
    """icons.py define EXACTAMENTE el registro vivo. Cada constante definida se
    puede consumir de dos maneras: desde un archivo distinto (rocket, los cuatro
    del shell y los del arranque) o desde la fábrica del propio archivo (la ruta del
    emblema la carga ``_icon_emblema``). Por eso se cuentan las cargas en TODO el árbol,
    icons.py incluido; una constante sin ninguna carga sigue fallando."""
    fuentes = _fuentes_gui()
    tree_icons = ast.parse(fuentes["icons.py"])
    definidos = {
        node.targets[0].id
        for node in tree_icons.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id.startswith("_ICON_")
    }
    assert definidos == set(_REGISTRO_ICONOS_VIVO), f"registro de iconos cambió: {sorted(definidos)}"

    cargas: dict[str, int] = {}
    for src in fuentes.values():
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.Name) and node.id in definidos and isinstance(node.ctx, ast.Load):
                cargas[node.id] = cargas.get(node.id, 0) + 1
    sin_consumidor = sorted(definidos - set(cargas))
    assert not sin_consumidor, f"iconos definidos sin consumidor: {sin_consumidor}"


# ── D3 — integridad del hero reactiva al estado ──────────────────────────────

#: Barra de integridad del hero: una variante CSS por estado del forja, y el
#: mapeo estado→variante vive en forge_dashboard.py. Antes era dorado a fuego
#: fijo (misa placa para "sin conflictos" y "en disputa", es decir mentía).
#:
#: Se congelan las DOS mitades de la tupla —color del sello Y variante de barra—
#: a propósito: el bug que D3 arregló de paso fue el COLOR (VIGILANTE pintaba el
#: verde de ESTABLE), y un contrato que sólo enumerara la variante lo dejaba
#: volver sin romper nada.
_ESTADOS_ESPERADOS = {
    "ESTABLE": ("#7fc08c", "estable"),
    "VIGILANTE": ("#e0a13c", "vigilante"),
    "EN DISPUTA": ("#e88a82", "disputa"),
}

#: Umbrales del estado enumerados sobre el conteo de conflictos, con AMBAS
#: fronteras (4 = último VIGILANTE, 5 = primer EN DISPUTA). Se verifican sobre el
#: HTML que el hero realmente emite, no sobre el mapeo: un inventario del dict no
#: distingue "la barra reacciona" de "la barra quedó fija o sin clase".
_UMBRALES_ESPERADOS = ((0, "ESTABLE"), (1, "VIGILANTE"), (4, "VIGILANTE"), (5, "EN DISPUTA"), (30, "EN DISPUTA"))


def test_integridad_del_hero_reactiva_por_estado() -> None:
    """D3: la barra del hero NO es siempre dorada — mapea el estado.

    (a) los tres estados congelados existen y el mapeo está definido en el
    módulo; (b) cada variante ``.sc-bar--<slug>`` existe en styles.css; (c) el
    gradiente dorado ya no aparece inline en el hero — si alguien lo
    reintroduce, el ancla rompe."""
    from sky_claw.app.gui.views.forge_dashboard import _ESTADO_FORJA

    assert set(_ESTADO_FORJA) == set(_ESTADOS_ESPERADOS), f"estado del forja cambió: {sorted(_ESTADO_FORJA)}"
    for estado, (color, slug) in _ESTADOS_ESPERADOS.items():
        assert _ESTADO_FORJA[estado] == (color, slug), (
            f"{estado} mapeado a {_ESTADO_FORJA[estado]} (esperado {(color, slug)})"
        )
        assert f".sc-bar--{slug}" in _STYLES, f"styles.css sin receta .sc-bar--{slug}"
    # El gradiente dorado NO puede estar inline en el hero:
    assert "linear-gradient(90deg,#8a6c38,#ecd9a8)" not in _FORGE, "gradiente dorado reintroducido inline en el hero"


def test_integridad_del_hero_pinta_el_estado_en_el_html_renderizado() -> None:
    """D3: el panel RENDERIZADO deriva del conteo de conflictos.

    Enumerar el mapeo no alcanza — es la diferencia entre "las recetas existen" y
    "la barra es señal". Sobre el HTML real de :func:`_integridad_html` esto ataja
    las tres regresiones que el inventario dejaba pasar: fijar el estado, borrar la
    clase dinámica ``sc-bar--{variante}`` (que deja la barra SIN fondo, porque D3
    se llevó el gradiente inline) y devolver el color de sello de otro estado.
    """
    from sky_claw.app.gui.views.forge_dashboard import _integridad_html

    for conflicts, estado in _UMBRALES_ESPERADOS:
        color, variante = _ESTADOS_ESPERADOS[estado]
        html = _integridad_html(conflicts)
        assert f"sc-bar--{variante}" in html, f"{conflicts} conflictos: la barra no lleva sc-bar--{variante}"
        assert f"color:{color};" in html, f"{conflicts} conflictos: el sello no pinta {color} ({estado})"
        assert f"◆ {estado}" in html, f"{conflicts} conflictos: el sello no dice {estado}"
        ajenas = {slug for _, slug in _ESTADOS_ESPERADOS.values()} - {variante}
        for otra in sorted(ajenas):
            assert f"sc-bar--{otra}" not in html, f"{conflicts} conflictos: se coló la variante ajena {otra}"


def test_el_hero_consume_el_seam_de_integridad() -> None:
    """D3: el cartel del hero se emite por el seam puro, no por un f-string suelto.

    Sin esto el seam podría quedar verde y muerto mientras ``_hero`` sigue
    construyendo su propia barra: el test de arriba pasaría y la GUI no reaccionaría.
    Entre los dos está ``_fragua_panel``, que redibuja sólo el cartel cuando algo
    empieza o termina de correr.
    """
    consumidores_de_integridad: set[str] = set()

    class _Buscador(ast.NodeVisitor):
        def __init__(self) -> None:
            self._pila: list[str] = []

        def _con_pila(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            self._pila.append(node.name)
            self.generic_visit(node)
            self._pila.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._con_pila(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._con_pila(node)

        def visit_Call(self, node: ast.Call) -> None:
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "html"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "ui"
            ):
                argumentos = list(node.args) + [kw.value for kw in node.keywords]
                for arg in argumentos:
                    if (
                        isinstance(arg, ast.Call)
                        and isinstance(arg.func, ast.Name)
                        and arg.func.id == "_integridad_html"
                    ):
                        consumidores_de_integridad.add(self._pila[-1] if self._pila else "<módulo>")
            self.generic_visit(node)

    _Buscador().visit(ast.parse(_FORGE))
    assert consumidores_de_integridad == {"_fragua_panel"}, (
        f"Consumidores de ui.html(_integridad_html(...)) inesperados: {consumidores_de_integridad} "
        "(esperado {'_fragua_panel'})"
    )
    dibujan_el_cartel = {
        funcion.name
        for funcion in ast.walk(ast.parse(_FORGE))
        if isinstance(funcion, ast.FunctionDef)
        and any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_fragua_panel"
            for n in ast.walk(funcion)
        )
    }
    assert dibujan_el_cartel == {"_hero"}

    # La clase sólo puede nacer en el seam: si reaparece en otra función, hay una
    # segunda barra que este contrato no cubre (el hermano del que avisa AGENTS.md).
    fuera_del_seam = [
        nodo.name
        for nodo in ast.walk(ast.parse(_FORGE))
        if isinstance(nodo, ast.FunctionDef) and nodo.name != "_integridad_html" and "sc-bar--" in ast.unparse(nodo)
    ]
    assert not fuera_del_seam, f"sc-bar-- construido fuera del seam de integridad: {fuera_del_seam}"


# ── C2 — recetas de botón centralizadas ──────────────────────────────────────

#: Variantes semánticas válidas de la familia ``.sc-btn`` (sección 6b de styles.css).
_VARIANTES_SC_BTN = frozenset({"gold", "ghost", "danger"})

#: Propiedades de la receta visual central: un consumidor C2 NO puede
#: redefinirlas inline. Lo que sí conserva inline es geometría/contexto
#: (padding, margin, gap, display, tamaño, tipografía puntual, la sombra del
#: CTA y su transición). La verificación es ESTRUCTURAL — nombre de propiedad
#: declarado en el ``.style(...)``, no grafía: ``border:1px solid rgba(197,82,74,.5)``
#: y ``border : 1px solid rgba(197, 82, 74, 0.5)`` son la MISMA violación.
_PROPIEDADES_RECETA_CENTRAL = frozenset(
    {
        "color",
        "background",
        "background-color",
        "background-image",
        "border",
        "border-color",
        "border-width",
        "border-style",
        "border-radius",
        "font-family",
        "font-weight",
        "cursor",
    }
)

#: Inventario C2 EXHAUSTIVO de los consumidores de la familia en el shell:
#: identidad estable → variante. La identidad es ``función:variable_asignada``
#: (mismo anclaje por función que el censo de ``sc-scroll``; el número de línea
#: NO participa porque las líneas cambian con cualquier reflow). Igualdad
#: exacta, no muestreo: agregar, quitar o cambiar la variante de un consumidor
#: rompe el test.
_CONSUMIDORES_C2: dict[str, str] = {
    # La solicitud de aprobación (modal global y Puerta de Descargas) es una sola pieza.
    "_edicto:denegar": "danger",
    "_edicto:aprobar": "gold",
    "_ritual_feedback_panel:r": "gold",
    "_ritual_card:fase2": "gold",
    # Control de sólo lectura de la etapa 6 en la copia con lector WB315.
    "_rituales:boton": "ghost",
    "_hero:btn": "gold",
    # «Nueva charla», en la cabecera del chat.
    "_asistente:nueva": "ghost",
    "_mods_screen:upd_btn": "gold",
    "_conflicts_screen:scan_btn": "gold",
    # Escaneo profundo (xEdit): secundario del escaneo liviano. Antes copiaba la receta en línea.
    "_conflicts_screen:deep_btn": "ghost",
    "_conflict_row:btn": "gold",
    "_open_resolve_dialog:cancel": "ghost",
    "_open_resolve_dialog:ok": "gold",
    # Rig MVP 2026-12-07 (P12): «Liberar cuarentena» del lock huérfano y su modal de evidencia.
    # Lo dibujan el panel de la etapa 9 y «Forjar Cuerpos».
    "_boton_liberar_cuarentena:boton": "gold",
    "_open_liberar_cuarentena_dialog:cancel": "ghost",
    "_open_liberar_cuarentena_dialog:ok": "gold",
    "_settings_screen:btn": "gold",
    "_downloads_screen:pedir": "gold",
    "_placeholder:b": "gold",
    "_bodyslide_eleccion_panel:guardar": "ghost",
    "_bodyslide_eleccion_panel:forjar": "gold",
    # D-N7: un botón por outfit en conflicto; dorado el ganador guardado, fantasma el resto.
    "_bodyslide_choques:ganador": "gold",
    "_bodyslide_choques:candidato": "ghost",
    # «Volver a la configuración anterior» de BodySlide, cerrar su aviso y el modal de confirmación.
    "_bodyslide_traba:restaurar": "gold",
    "_bodyslide_traba:entendido": "ghost",
    "_open_restaurar_bodyslide_dialog:cancel": "ghost",
    "_open_restaurar_bodyslide_dialog:ok": "gold",
    # P11 (rig MVP 2026-12-07): «Habilitar orden de carga» del resultado de LOOT y su modal de confirmación.
    "_ritual_loot_result_panel:habilitar": "gold",
    "_open_habilitar_orden_dialog:cancel": "ghost",
    "_open_habilitar_orden_dialog:ok": "gold",
    # P24 (rig MVP 10/12): «Recuperar orden de carga» del resultado de LOOT y su modal de confirmación.
    "_ritual_loot_result_panel:recuperar": "gold",
    "_open_recuperar_orden_dialog:cancel": "ghost",
    "_open_recuperar_orden_dialog:ok": "gold",
    "_sidebar:cerrar": "ghost",
    "_open_cerrar_dialog:cancel": "ghost",
    "_open_documento_legal_dialog:cerrar": "ghost",
    "_open_cerrar_dialog:ok": "danger",
}

#: Botones del shell deliberadamente FUERA de C2, decididos por identidad
#: semántica (no una allowlist anónima): conservan receta propia porque su
#: aspecto es dinámico por estado o icónico-minimalista. Si alguno adopta
#: ``.sc-btn`` o desaparece, el test rompe: salir de esta familia también es
#: una decisión consciente que hay que escribir acá.
_EXCEPCIONES_FUERA_DE_C2: dict[str, str] = {
    "_nav_item:btn": "ítem de navegación del sidebar: fondo/marker dinámicos por estado activo",
    "_modo_local_panel:btn": "toggle Modo local: color/borde dinámicos según el estado on/off",
    "_ritual_feedback_panel:x": "botón icónico × de dismiss del panel de feedback",
    "_ritual_loot_result_panel:x": "botón icónico × de dismiss del panel de resultado estructurado de LOOT (H-02)",
    "_ritual_preflight_panel:x": "botón icónico × de dismiss del panel de preflight",
    "_parallax_diagnostico_panel:x": "botón icónico × de dismiss del panel de diagnóstico de parallax (NP-A0i)",
    "_bodyslide_eleccion_panel:x": "botón icónico × de dismiss del panel de elección de BodySlide",
    "_header:gear": "botón icónico de Ajustes 40×40 (gear, sin texto)",
    "_ritual_card:b": "acción de tarjeta de ritual: color/borde dinámicos por estado del tool",
    "_orden_carga:vb": "link subrayado «Ver Todo», sin caja de botón",
    "_asistente:sb": "botón icónico de envío del chat (flecha)",
}

#: El CTA hero extiende la transición de la receta (transform/box-shadow);
#: pisarla SIN ``filter`` deja el brightness del hover cambiando sin transición.
_TRANSICION_DEBE_INCLUIR_FILTER = frozenset({"_hero:btn"})


@dataclass(frozen=True)
class _Boton:
    """Estado de clases/estilos de un botón del censo (``None`` = estilo
    dinámico no verificable por AST)."""

    clases: frozenset[str]
    estilos: tuple[str | None, ...]
    keywords: bool


def _es_llamada_ui(node: ast.AST, metodo: str) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "ui"
        and node.func.attr == metodo
    )


def _desarmar_cadena(expresion: ast.expr) -> tuple[ast.expr, list[tuple[str, ast.Call]]]:
    """Desarma una cadena de métodos ``a.b(...).c(...)`` → (raíz, eslabones).

    Devuelve la raíz de la cadena (``Name('ui')`` para llamadas ``ui.*``) y los
    eslabones como pares ``(nombre_método, Call)`` del más externo al más interno.
    """
    eslabones: list[tuple[str, ast.Call]] = []
    actual: ast.expr = expresion
    while isinstance(actual, ast.Call) and isinstance(actual.func, ast.Attribute):
        eslabones.append((actual.func.attr, actual))
        actual = actual.func.value
    return actual, eslabones


def _inventario_botones() -> dict[str, _Boton]:
    """Censo AST determinístico de TODO botón emitido por forge_dashboard.py.

    Identidad ``función_contenedora:variable`` — estable ante reflow de líneas.
    Para un botón sin variable, ``función:botón#<ordinal>`` por orden de
    aparición dentro de la función (documentado: un botón nuevo sin variable
    desplaza los ordinales y rompe el ancla a propósito — obliga a clasificarlo
    antes de dejarlo pasar). Funciones anidadas se unen con ``.``.

    Solo captura botones que encabezan la expresión de un statement (asignación
    o expresión). Otras formas (``with ui.element(...) as b``, botones anidados
    en argumentos) quedan fuera del inventario pero el censo total los cuenta,
    así que el test rompe fail-closed en lugar de dejarlos pasar sin clasificar.
    """
    arbol = ast.parse(_FORGE)
    inventario: dict[str, _Boton] = {}

    class _Visitante(ast.NodeVisitor):
        def __init__(self) -> None:
            self._pila: list[str] = []
            self._anonimos: dict[str, int] = {}

        def _con_funcion(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            self._pila.append(node.name)
            self.generic_visit(node)
            self._pila.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._con_funcion(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._con_funcion(node)

        def visit_Assign(self, node: ast.Assign) -> None:
            if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                self._registrar(node.targets[0].id, node.value)
            self.generic_visit(node)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            if isinstance(node.target, ast.Name) and node.value is not None:
                self._registrar(node.target.id, node.value)
            self.generic_visit(node)

        def visit_Expr(self, node: ast.Expr) -> None:
            self._registrar(None, node.value)
            self.generic_visit(node)

        def _registrar(self, variable: str | None, expresion: ast.expr) -> None:
            base, eslabones = _desarmar_cadena(expresion)
            if not (isinstance(base, ast.Name) and base.id == "ui"):
                return
            elemento = next((llamada for attr, llamada in eslabones if attr == "element"), None)
            if (
                elemento is None
                or not elemento.args
                or not isinstance(elemento.args[0], ast.Constant)
                or elemento.args[0].value != "button"
            ):
                return
            funcion = ".".join(self._pila) if self._pila else "<módulo>"
            if variable is None:
                ordinal = self._anonimos.get(funcion, 0) + 1
                self._anonimos[funcion] = ordinal
                variable = f"botón#{ordinal}"
            clases: set[str] = set()
            estilos: list[str | None] = []
            keywords = False
            for attr, llamada in eslabones:
                # add/remove/replace por keyword modifican el conjunto final de
                # clases/estilos sin pasar por los args posicionales: fail-closed,
                # el parser no los interpreta.
                keywords = keywords or bool(llamada.keywords)
                for arg in llamada.args:
                    if attr == "classes" and isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        clases |= set(arg.value.split())
                    elif attr == "style":
                        # Un estilo dinámico (f-string) podría esconder cualquier
                        # propiedad: se marca None y el test lo exige verificable.
                        estilos.append(arg.value if isinstance(arg, ast.Constant) else None)
            inventario[f"{funcion}:{variable}"] = _Boton(frozenset(clases), tuple(estilos), keywords)

    _Visitante().visit(arbol)
    return inventario


def _censo_total_de_botones() -> int:
    """Todo botón posible del shell: ``ui.element("button")``, cualquier
    ``ui.element`` con tag dinámico no verificable, y los componentes botón de
    Quasar (``ui.button``/``ui.icon_button``/``ui.toggle_button``) — ninguna de
    estas formas existe hoy fuera del inventario; su aparición rompe el test."""
    arbol = ast.parse(_FORGE)
    total = 0
    for node in ast.walk(arbol):
        if _es_llamada_ui(node, "element") and node.args:
            primero = node.args[0]
            if (isinstance(primero, ast.Constant) and primero.value == "button") or not isinstance(
                primero, ast.Constant
            ):
                total += 1
        elif any(_es_llamada_ui(node, metodo) for metodo in ("button", "icon_button", "toggle_button")):
            total += 1
    return total


def _declaraciones(estilos: tuple[str | None, ...]) -> dict[str, str]:
    """Aplana los strings ``.style(...)`` en pares propiedad→valor."""
    props: dict[str, str] = {}
    for bloque in estilos:
        for declaracion in bloque.split(";"):
            if ":" not in declaracion:
                continue
            propiedad, _, valor = declaracion.partition(":")
            props[propiedad.strip().lower()] = valor.strip()
    return props


def test_botones_c2_del_shell_inventario_exhaustivo_y_sin_receta_inline() -> None:
    """C2: los consumidores del shell usan ``.sc-btn`` + exactamente UNA
    variante semántica, y ninguna redeclara inline la receta central.

    A diferencia de un regex sobre la receta (que un cambio de whitespace, un
    ``var(...)`` o un ``0.5`` evadía), este ancla es por AST: enumera TODOS los
    botones del archivo y particiona en consumidores C2 + excepciones
    deliberadas por IGUALDAD EXACTA. Un botón nuevo sin clasificar, un
    consumidor que pierde su clase, o una receta reintroducida bajo cualquier
    grafía rompen el test (AGENTS.md: enumerar, no muestrear).
    """
    inventario = _inventario_botones()
    total = _censo_total_de_botones()
    assert len(inventario) == total, (
        f"hay {total - len(inventario)} botón(es) que el inventario no captura "
        "(with-as, anidado en argumentos, ui.button de Quasar…): clasifícalo en "
        "_CONSUMIDORES_C2 o _EXCEPCIONES_FUERA_DE_C2 antes de dejarlo pasar"
    )

    con_familia = {identidad for identidad, boton in inventario.items() if "sc-btn" in boton.clases}
    sin_familia = set(inventario) - con_familia
    assert con_familia == set(_CONSUMIDORES_C2), (
        f"el conjunto de consumidores C2 cambió: extra={sorted(con_familia - set(_CONSUMIDORES_C2))}, "
        f"faltante={sorted(set(_CONSUMIDORES_C2) - con_familia)}"
    )
    assert sin_familia == set(_EXCEPCIONES_FUERA_DE_C2), (
        f"el conjunto de excepciones deliberadas cambió: extra={sorted(sin_familia - set(_EXCEPCIONES_FUERA_DE_C2))}, "
        f"faltante={sorted(set(_EXCEPCIONES_FUERA_DE_C2) - sin_familia)}"
    )

    for identidad, variante in _CONSUMIDORES_C2.items():
        boton = inventario[identidad]
        # Igualdad exacta de clases: sc-btn presente, UNA variante, la esperada,
        # y ninguna clase extra sin decisión consciente.
        assert boton.clases == {"sc-btn", f"sc-btn--{variante}"}, (
            f"{identidad}: clases inesperadas {sorted(boton.clases)}; el contrato espera "
            f"sc-btn + exactamente la variante {variante}"
        )
        assert not boton.keywords, (
            f"{identidad}: .classes()/.style() con keywords (add/remove/replace) no verificables "
            "por el parser; el contrato exige los literales posicionales"
        )
        assert all(estilo is not None for estilo in boton.estilos), (
            f"{identidad}: .style() dinámico no verificable por AST; el contrato exige "
            "un literal para poder congelar las propiedades"
        )
        declaradas = _declaraciones(boton.estilos)
        reintroducidas = sorted(set(declaradas) & _PROPIEDADES_RECETA_CENTRAL)
        assert not reintroducidas, f"{identidad}: receta central reintroducida inline: {reintroducidas}"
        if identidad in _TRANSICION_DEBE_INCLUIR_FILTER:
            assert "filter" in declaradas.get("transition", ""), (
                f"{identidad}: su transition inline pisa la de .sc-btn sin incluir filter "
                "(el brightness del hover cambiaría sin transición)"
            )


def _reglas_independientes(selector: str) -> list[str]:
    """Cuerpos de las reglas planas de styles.css cuyo selector coincide como
    SELECTOR INDEPENDIENTE: anclado al inicio de línea, así un selector
    compuesto (``.contenedor .sc-btn--gold {``) no cuenta como la receta —
    solo una regla global ``.sc-btn--gold {`` alimenta a los 13 consumidores.
    (Un ``index``/search sin anclar además confundiría ``.sc-btn:disabled``
    con ``.sc-btn:disabled:hover``.)"""
    patron = rf"(?m)^[ \t]*{re.escape(selector)}[ \t]*\{{"
    return [
        _STYLES[coincidencia.end() : _STYLES.index("}", coincidencia.end())]
        for coincidencia in re.finditer(patron, _STYLES)
    ]


def _regla_css(selector: str) -> str:
    reglas = _reglas_independientes(selector)
    assert len(reglas) == 1, f"selector independiente ausente o duplicado en styles.css: {selector}"
    return reglas[0]


def test_receta_sc_btn_centralizada_con_estado_disabled() -> None:
    """C2 (styles.css): la receta vive ÚNICAMENTE acá y la familia tiene los
    estados completos que exige el roadmap — base, hover, active (foco de
    teclado cubierto por la política global :focus-visible, ya anclada) y
    disabled, hoy explícito.

    El disabled usa ``:disabled`` porque NiceGUI aplica ``element.props("disabled")``
    como el atributo HTML ``disabled`` del ``<button>`` nativo (nicegui.js pasa
    los props a ``Vue.h(tag nativo, props)``), así que la pseudo-clase es el
    selector real que coincide. Un botón que no responde no debe sugerir
    interacción: el mismo mecanismo ``filter`` del hover llevado a gris apagado
    (atenúa la receta sin arrastrar el texto con opacity), cursor honesto y
    sin estados :hover/:active engañosos ni animaciones.
    """
    # La variante oro vive en SU bloque de styles.css. La verificación es sobre
    # el bloque y por propiedad, no un conteo global de la grafía del gradiente:
    # hay otras familias doradas en el tema (var(--sky-gold), var(--sky-gold-deep))
    # deliberadamente fuera de C2, y la no-reintroducción inline en los
    # consumidores ya la garantiza el inventario AST.
    assert len(_reglas_independientes(".sc-btn--gold")) == 1, (
        ".sc-btn--gold debe declararse exactamente una vez como regla independiente"
    )
    oro = _declaraciones((_regla_css(".sc-btn--gold"),))
    assert oro["background"].startswith("linear-gradient(180deg"), "la receta oro es un gradiente vertical"
    for parada in ("#f3dca0", "#c8a86a", "#9c7a40"):
        assert parada in oro["background"], f"stop {parada} ausente de la receta oro"
    assert "#1c130a" in oro["color"], "la tinta del CTA es oscura"
    assert "#f6e6bd" in oro["border"], "el filo del CTA es claro"
    for variante in _VARIANTES_SC_BTN:
        assert f".sc-btn--{variante}" in _STYLES, f"falta la variante .sc-btn--{variante} en styles.css"

    # Normalizado por _declaraciones: no depende del whitespace del CSS.
    bloque = _declaraciones((_regla_css(".sc-btn:disabled"),))
    assert bloque.get("cursor") == "not-allowed", "el cursor debe denegar la interacción"
    assert "filter" in bloque, "el estado debe comunicarse atenuando la receta via filter"

    hover = _declaraciones((_regla_css(".sc-btn:disabled:hover"),))
    assert "filter" in hover, ":hover sobre un botón deshabilitado no puede aplicar el brightness(1.07) del válido"

    activo = _declaraciones((_regla_css(".sc-btn:disabled:active"),))
    assert activo.get("transform") == "none", ":active no debe hundir un botón que no responde"


# ── D2 — lore rotatorio del wizard ───────────────────────────────────────────

#: Las cinco frases del lore, congeladas como un todo (igualdad literal,
#: patrón del repo). Un cambio silencioso de UNA rompe el ancla. Textos
#: originales, cero material de Bethesda.
_LORE_D2 = (
    "No todos los descansos son derrotas: a veces el dragón duerme para que la forja aguante.",
    "Un orden de carga bien atado vale más que diez mods brillantes mal pertrechados.",
    "LOOT ordena, xEdit confiesa, DynDOLOD revela: cada herramienta a su ritual.",
    "Que cada cambio tenga prueba y cada prueba tenga nombre — eso separa la forja del fuego.",
    "El viento de la garganta no borra las runas, si alguien las grabó de verdad.",
)


def test_lore_d2_del_wizard_inventario_y_mecanica() -> None:
    """D2: el wizard de primer arranque trae una cita al pie que rota
    automáticamente (estilo pantalla de carga). El ancla congela (i) el inventario
    literal, (ii) el ciclo, (iii) el marcador de destino, (iv) el apagado del
    timer cuando el modal cerró (sin seguir corriendo sobre un DOM muerto),
    (v) el arranque desfasado (``immediate=False`` — la NiceGUI pinned tiene
    immediate=True por defecto y saltaba la primera cita) y (vi) la guarda no
    por excepción sino por estado del elemento (NiceGUI 3.12 no lanza en
    ``content=`` sobre un borrado; un ``except RuntimeError`` sería código muerto)."""
    from sky_claw.app.gui.setup_wizard import _WIZARD_LORE, _lore_markup

    # (i) Las 5 frases, exactamente como se escribieron y en ese orden.
    assert tuple(_WIZARD_LORE) == _LORE_D2

    # (ii) Marcado del destino — si el id cambia, el ciclo JS deja de apuntarlo.
    markup = _lore_markup("test")  # pantalla de carga: una frase ya visible
    assert 'id="sky-wizard-lore"' in markup, "falta el id del marcador de lore"
    assert "'EB Garamond'" in markup and "font-style:italic" in markup, "la cita no está en la tipografía narrativa"

    # (iii+iv+v+vi) Ciclo y timer con arranque diferido + dos líneas de defensa:
    # un chequeo de estado antes de mutar + un apagado explícito al cerrar.
    src_wizard = (_GUI_DIR / "setup_wizard.py").read_text(encoding="utf-8")
    assert "itertools.cycle(_WIZARD_LORE)" in src_wizard, "falta el ciclo de lore en el wizard"
    assert "ui.timer(6.0, self._rotate_lore, immediate=False)" in src_wizard, (
        "falta el timer de rotación con inicio diferido"
    )
    assert "self._lore_el.is_deleted" in src_wizard, (
        "falta la guarda por estado del elemento (NiceGUI 3.12 no lanza RuntimeError)"
    )
    arbol_wizard = ast.parse(src_wizard)
    desactivadores_timer = {
        fn.name
        for fn in ast.walk(arbol_wizard)
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "deactivate"
            and isinstance(n.func.value, ast.Attribute)
            and n.func.value.attr == "_lore_timer"
            for n in ast.walk(fn)
        )
    }
    assert {"_validate_and_save", "_rotate_lore"} <= desactivadores_timer, (
        f"el timer de lore debe desactivarse tanto en el callback fail-safe como explícitamente al cerrar: {desactivadores_timer}"
    )


def test_lore_d2_timer_se_apaga_si_el_elemento_llego_borrado() -> None:
    """Comportamiento RED-proof (los reviewers señalaron que la ancla por texto
    no reproduce el lifecycle): levanto el modal sin build() y con un elemento
    marcado borrado — como pasa cuando el overlay se cierra — y el callback
    DEBE apagar su timer sin mutar el elemento, no colgarlo en sesión."""
    from sky_claw.app.gui import setup_wizard as wizard_mod

    class FakeElementoBorrado:
        is_deleted: bool = True
        content: str | None = None

    class FakeTimer:
        active: bool = True

        def deactivate(self) -> None:
            self.active = False

    wiz = object.__new__(wizard_mod.SetupWizardModal)
    wiz._lore_el = FakeElementoBorrado()
    wiz._lore_timer = FakeTimer()
    wiz._lore_iter = __import__("itertools").cycle(wizard_mod._WIZARD_LORE)

    wiz._rotate_lore()

    assert wiz._lore_timer is None, "el timer debe desactivarse y limpiarse"
    assert wiz._lore_el.content is None, "el elemento borrado no debe mutarse"


def test_lore_d2_timer_arranca_desfasado_y_rota_en_vida() -> None:
    """Complemento del contrato: con un elemento VIVO el callback _rotate_lore()
    de producción rota una cita distinta (salta al siguiente índice del ciclo)
    cada vez que el timer lo dispara, actualiza content con el markup correcto
    y mantiene el timer activo sin ejecutar cleanup."""
    import itertools

    from sky_claw.app.gui import setup_wizard as wizard_mod
    from sky_claw.app.gui.setup_wizard import _WIZARD_LORE, _lore_markup

    class FakeElementoVivo:
        is_deleted: bool = False
        content: str = ""

    class FakeTimer:
        active: bool = True

        def deactivate(self) -> None:
            self.active = False

    wiz = object.__new__(wizard_mod.SetupWizardModal)
    wiz._lore_iter = itertools.cycle(_WIZARD_LORE)
    primera_frase = next(wiz._lore_iter)
    segunda_frase = _WIZARD_LORE[1]
    wiz._lore_el = FakeElementoVivo()
    wiz._lore_el.content = _lore_markup(primera_frase)
    timer = FakeTimer()
    wiz._lore_timer = timer

    # Ejecuta el método DE PRODUCCIÓN
    wiz._rotate_lore()

    # 1. el contenido cambia a la siguiente frase
    assert segunda_frase in wiz._lore_el.content
    assert primera_frase != segunda_frase
    # 2. el markup contiene la frase correcta
    assert wiz._lore_el.content == _lore_markup(segunda_frase)
    # 3. el timer permanece activo mientras el elemento está vivo
    assert timer.active is True
    # 4. _lore_timer NO queda None
    assert wiz._lore_timer is not None
    assert wiz._lore_timer is timer
    # 5. la ruta no ejecuta la lógica de cleanup
    assert wiz._lore_el.is_deleted is False


# ── D6 — rombo ◆ como glifo de estado ─────────────────────────────────────────


def test_rombo_d6_como_glifo_de_estado() -> None:
    """D6: el rombo ◆ (no emoji, de bloque permitido) es el vocabulario de estado
    en los sitios que el roadmap señala. Cada superficie se ancla por separado
    (una por bloque; el find del hero no absorbe al resto):

    - hero: sello `◆ {_e(estado)}`.
    - badges de Disputas/Resueltas: `◆ {len(...)}` cada uno por expr.
    - registro de la Puerta: la fila lleva rombo aria-hidden + la etiqueta
      textual del estado visible. El ciclo recorre TODO el mapa _STATUS_COLORS
      y congela la correspondencia exacta con _STATUS_LABELS.
    """
    from sky_claw.app.gui.views.forge_dashboard import (
        _STATUS_COLORS,
        _STATUS_LABELS,
        _task_log_row_html,
    )

    # (1) Hero: el sello usa el glifo delante del estado.
    assert "◆ {_e(estado)}" in _FORGE, "el hero perdió el rombo-firma de estado"

    # (2) Cada badge enumerado por su expresión exacta, no por muestreo:
    assert "◆ {len(conflicts)}" in _FORGE, "header de Disputas sin el rombo"
    assert "◆ {len(resolved)}" in _FORGE, "header de Resueltas sin el rombo"

    # (3) Congelar contrato exacto de etiquetas de estado
    etiquetas_esperadas = {
        "ok": "OK",
        "success": "OK",
        "registered": "REGISTRADO",
        "unvalidated": "SIN VALIDAR",
        "failed": "FALLÓ",
        "error": "ERROR",
    }
    assert etiquetas_esperadas == _STATUS_LABELS, "El mapa _STATUS_LABELS diverge del inventario canónico"
    assert set(etiquetas_esperadas) == set(_STATUS_COLORS), (
        "_STATUS_COLORS y _STATUS_LABELS deben cubrir exactamente los mismos estados"
    )

    # (4) Registro de la Puerta: cada estado del mapa → rombo color + etiqueta visible exacta.
    for estado, color in _STATUS_COLORS.items():
        fila = _task_log_row_html({"action": "instalar", "mod_name": "X", "status": estado, "created_at": ""})
        assert ">◆<" in fila, f"falta el rombo en la fila para estado={estado}"
        assert 'aria-hidden="true"' in fila, "el rombo debe ser decorativo: la etiqueta es la señal"
        assert f"[{etiquetas_esperadas[estado]}]" in fila, (
            f"la etiqueta exacta [{etiquetas_esperadas[estado]}] para el estado {estado} no está presente en la fila"
        )
        assert color in fila, f"el color del estado {estado} no está en la fila"

    # (5) El punto solo-rombo ya no debería presentar una clase radial por solo color.
    fila = _task_log_row_html({"action": "instalar", "mod_name": "X", "status": "ok", "created_at": ""})
    assert "border-radius:50%; background:" not in fila, "queda dot CSS redundante junto al rombo"


# ── Fragmentos ui.html como ítems del flex (display:contents) ────────────────

#: Funciones del shell que emiten un ``ui.html`` con VARIOS hijos de nivel
#: superior pensados como ítems del flex/grid de su contenedor (ícono + etiqueta
#: + contador del nav, índice + nombre + estado de la fila de mod…). ``ui.html``
#: los envuelve en un ``<div>`` de bloque propio: sin ``display:contents`` en
#: ese wrapper el flex no los alcanza y se apilan (ícono arriba, etiqueta abajo,
#: ``flex:1`` sin efecto). Igualdad exacta: quitar el fragmento de un consumidor
#: o sumar uno nuevo rompe el ancla hasta decidirlo acá.
_CONSUMIDORES_FRAGMENTO = frozenset(
    {
        "_nav_item",
        "_modo_local_panel",
        # El grid del botón centra el sol o la luna del modo de Enterprise.
        "_atajo_modo_enterprise",
        "_header",
        "_hero",
        "_ritual_card",
        "_orden_carga",
        "_mod_row",
        "_conflicts_screen",
        "_resolved_section",
        "_conflict_row",
        "_ritual_feedback_panel",
        # El cartel «ESTADO DE LA FORJA»: ítem del flex del hero, al lado del CTA.
        "_fragua_panel",
        # P-3c-2: el panel de progreso/cuarentena de la etapa 9.
        "_etapa9_estado_panel",
        # La cabecera del chat: emblema, título y «Nueva charla» en la misma fila.
        "_asistente",
    }
)


def _funciones_con_fragmento() -> tuple[set[str], list[str]]:
    """Censo AST de ``ui.html(...).style(...)`` en el shell.

    Devuelve ``(funciones que pasan _FRAGMENTO, usos con un literal)``: el valor
    vive en UNA constante para que el censo no dependa de la grafía — un
    ``.style("display: contents")`` suelto quedaría fuera del ancla, así que se
    reporta como violación.
    """
    consumidores: set[str] = set()
    literales: list[str] = []

    class _Buscador(ast.NodeVisitor):
        def __init__(self) -> None:
            self._pila: list[str] = []

        def _con_pila(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            self._pila.append(node.name)
            self.generic_visit(node)
            self._pila.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._con_pila(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._con_pila(node)

        def visit_Call(self, node: ast.Call) -> None:
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "style"
                and _es_llamada_ui(node.func.value, "html")
                and node.args
            ):
                funcion = self._pila[-1] if self._pila else "<módulo>"
                arg = node.args[0]
                if isinstance(arg, ast.Name) and arg.id == "_FRAGMENTO":
                    consumidores.add(funcion)
                elif isinstance(arg, ast.Constant) and "contents" in str(arg.value):
                    literales.append(funcion)
            self.generic_visit(node)

    _Buscador().visit(ast.parse(_FORGE))
    return consumidores, literales


def test_fragmentos_html_del_shell_participan_del_flex() -> None:
    """Los fragmentos multi-hijo del shell viajan con ``display:contents``.

    Propiedad del mecanismo, no del caso: un hijo de ``ui.html`` sólo es ítem del
    flex/grid del contenedor si el wrapper que agrega NiceGUI no genera caja. El
    defecto era de TODA la familia (nav, toggle del header, filas, cabeceras,
    tarjetas, toast), no de un call-site: el censo del shell la congela entera.
    """
    from sky_claw.app.gui.gui_helpers import _FRAGMENTO

    assert _FRAGMENTO == "display:contents"
    consumidores, literales = _funciones_con_fragmento()
    assert not literales, f"display:contents literal fuera de _FRAGMENTO en: {literales}"
    assert consumidores == _CONSUMIDORES_FRAGMENTO, (
        f"el censo de fragmentos cambió: extra={sorted(consumidores - _CONSUMIDORES_FRAGMENTO)}, "
        f"faltante={sorted(_CONSUMIDORES_FRAGMENTO - consumidores)}"
    )


#: El único sitio donde ``display:contents`` puede aparecer como literal: la
#: definición de la constante en gui_helpers.py. Cualquier otro literal en el
#: paquete GUI (shell, wizard o un módulo nuevo) es una duplicación que se salta
#: la constante — y el mecanismo aplica a CUALQUIER ``ui.html`` multi-hijo dentro
#: de un flex/grid, no sólo al shell (revisión qodo en #627).
_DEFINICION_FRAGMENTO = '_FRAGMENTO = "display:contents"'


def test_display_contents_solo_vive_en_la_constante_compartida() -> None:
    """Ningún ``.py`` de la GUI usa el literal ``display:contents`` salvo la
    definición de ``_FRAGMENTO`` en gui_helpers.py.

    El ancla del shell (arriba) sólo mira forge_dashboard.py; un fragmento nuevo
    en setup_wizard.py u otro módulo del paquete tendría el mismo bug de
    apilamiento y ningún test lo veía. Este barre TODO el paquete: quien emita el
    literal en vez de importar la constante rompe el test — que es lo que obliga a
    mantener «una sola constante» real, no documentada.
    """
    patron = re.compile(r"display:\s*contents")
    infractores: list[str] = []
    definicion_hallada = False
    for archivo in sorted(_GUI_DIR.rglob("*.py")):
        for numero, linea in enumerate(archivo.read_text(encoding="utf-8").splitlines(), 1):
            # ignora comentarios documentales que nombran el valor
            linea_codigo = linea.split("#", 1)[0] if "#" in linea else linea
            if not patron.search(linea_codigo):
                continue
            rel = archivo.relative_to(_GUI_DIR).as_posix()
            if rel == "gui_helpers.py" and _DEFINICION_FRAGMENTO in linea_codigo:
                definicion_hallada = True
                continue
            infractores.append(f"{rel}:{numero}")
    assert definicion_hallada, "la definición de _FRAGMENTO desapareció de gui_helpers.py"
    assert not infractores, (
        "literal display:contents fuera de la constante _FRAGMENTO (importá _FRAGMENTO "
        f"de gui_helpers en su lugar): {infractores}"
    )


# ── Botones/toggles de Quasar: el color lo decide el tema (capas de NiceGUI 3) ──

#: Token de color SIN clase en Quasar. NiceGUI 3 carga los ``!important`` de
#: Quasar en la capa ``quasar_importants`` y, en la cascada, un ``!important``
#: EN CAPA le gana a cualquier ``!important`` sin capa (todo styles.css): con el
#: ``color="primary"`` por defecto de ``ui.button`` (y el ``toggle-color``
#: primary de QBtnToggle) Quasar agrega ``.bg-primary``/``.text-white``/
#: ``.text-primary`` y pisan la receta del tema sin que ningún gate lo vea — el
#: CTA del wizard salía ocre plano y el selector de proveedor en ámbar.
_TOKENS_BOTON = frozenset({"color=sc-tema", "text-color=sc-tema"})
_TOKENS_TOGGLE = frozenset({"toggle-color=sc-tema", "toggle-text-color=sc-tema"})


def _cadenas_quasar_del_paquete_gui() -> list[tuple[str, str, frozenset[str], frozenset[str]]]:
    """Censo AST de TODO ``ui.button``/``ui.toggle`` del paquete GUI.

    Para cada cadena MAXIMAL que arranca en uno de ellos devuelve
    ``(ubicación, componente, tokens de .props(), clases literales)``. Una forma
    que no encadena ``.props(...)`` (``b = ui.button(); b.props(...)``) aparece
    sin tokens y el test la rechaza: fail-closed, no se interpreta.
    """
    cadenas: list[tuple[str, str, frozenset[str], frozenset[str]]] = []
    for archivo in sorted(_GUI_DIR.rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        # Un eslabón es sub-expresión de otro cuando es el ``func.value`` de una
        # llamada: sólo cuentan las cadenas que NADIE más extiende.
        internos = {
            id(nodo.func.value)
            for nodo in ast.walk(arbol)
            if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute)
        }
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.Call) or id(nodo) in internos:
                continue
            base, eslabones = _desarmar_cadena(nodo)
            if not (isinstance(base, ast.Name) and base.id == "ui") or not eslabones:
                continue
            componente = eslabones[-1][0]
            if componente not in ("button", "toggle"):
                continue
            tokens: set[str] = set()
            clases: set[str] = set()
            for attr, llamada in eslabones:
                for arg in llamada.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        if attr == "props":
                            tokens |= set(arg.value.split())
                        elif attr == "classes":
                            clases |= set(arg.value.split())
            ubicacion = f"{archivo.relative_to(_GUI_DIR).as_posix()}:{nodo.lineno}"
            cadenas.append((ubicacion, componente, frozenset(tokens), frozenset(clases)))
    return cadenas


def _llamadas_quasar_crudas() -> int:
    total = 0
    for archivo in _GUI_DIR.rglob("*.py"):
        for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf-8"))):
            if _es_llamada_ui(nodo, "button") or _es_llamada_ui(nodo, "toggle"):
                total += 1
    return total


def test_botones_y_toggles_quasar_piden_el_color_del_tema() -> None:
    """Todo ``ui.button``/``ui.toggle`` del paquete GUI pide ``sc-tema``.

    Enumera la familia completa por AST (no los dos selectores de proveedor que
    motivaron el fix): Cámara de Ajustes y wizard son gemelos, y el CTA del
    wizard, su «Atrás» flat y los helpers ``create_cta_button``/acciones sufren
    el mismo mecanismo aunque hoy no estén todos en el shell vivo.
    """
    cadenas = _cadenas_quasar_del_paquete_gui()
    assert len(cadenas) == _llamadas_quasar_crudas(), "hay ui.button/ui.toggle fuera de una cadena analizable"
    assert cadenas, "el censo quedó vacío: el parser dejó de ver los componentes"

    faltantes = []
    for ubicacion, componente, tokens, clases in cadenas:
        requeridos = _TOKENS_TOGGLE if componente == "toggle" else _TOKENS_BOTON
        if not requeridos <= tokens:
            faltantes.append(f"{ubicacion} ({componente}): faltan {sorted(requeridos - tokens)}")
        # Ningún color de paleta Quasar puede reaparecer por props.
        colores = {t for t in tokens if t.split("=")[0] in ("color", "text-color", "toggle-color", "toggle-text-color")}
        assert colores <= requeridos, f"{ubicacion}: color de Quasar en props {sorted(colores - requeridos)}"
        if componente == "toggle":
            assert "sc-toggle" in clases, f"{ubicacion}: el selector no usa la receta .sc-toggle"
    assert not faltantes, "componentes Quasar sin el color del tema:\n" + "\n".join(faltantes)


def test_receta_sc_toggle_no_pelea_con_importants_de_quasar() -> None:
    """La receta ``.sc-toggle`` gana por ausencia de competencia, no a los golpes.

    Sin ``!important``: con el token ``sc-tema`` no hay regla de Quasar que
    compita y un ``!important`` sin capa igual perdería contra la capa
    ``quasar_importants``. El estado elegido se lee de ``aria-pressed`` (lo que
    QBtnToggle emite de verdad) y el switch de mods de ``--truthy``: los
    selectores muertos que apuntaban a clases inexistentes no vuelven.
    """
    reglas = [_STYLES[m.end() : _STYLES.index("}", m.end())] for m in re.finditer(r"(?m)^\.sc-toggle[^{]*\{", _STYLES)]
    assert reglas, "la receta .sc-toggle desapareció de styles.css"
    assert all("!important" not in regla for regla in reglas), ".sc-toggle no debe pelear con !important"
    assert '.sc-toggle .q-btn[aria-pressed="true"]' in _STYLES
    assert ".sky-mod-toggle .q-toggle__inner--truthy" in _STYLES
    # Sobre el CSS SIN comentarios: el comentario que documenta el retiro de un
    # selector muerto no debe dispararlo.
    sin_comentarios = re.sub(r"/\*.*?\*/", "", _STYLES, flags=re.DOTALL)
    for muerto in (".q-btn--active", "q-toggle__inner--active"):
        assert muerto not in sin_comentarios, f"selector de una clase que Quasar no emite: {muerto}"


def test_shell_forge_ocupa_el_viewport_con_scroll_interno() -> None:
    """El shell es una app de pantalla completa: alto fijo al viewport, scroll
    dentro de ``.sc-scroll`` y sin el padding de ``.nicegui-content``.

    Con ``min-height:100vh`` la página entera scrolleaba, el sidebar se estiraba
    con el contenido y la Vitalidad del Sistema quedaba bajo el pliegue; el
    padding de NiceGUI dejaba además un marco de 16px de piedra alrededor.
    """
    assert "height:100vh; width:100%; overflow:hidden;" in _FORGE
    assert "min-height:100vh" not in _FORGE
    assert '.classes("sc-shell")' in _FORGE
    # El reset del padding es INCONDICIONAL (regla plana .nicegui-content), no vía
    # el selector de padre :has(.sc-shell): :has() no está en Safari <15.4 ni
    # Firefox <121 y su ausencia resucitaba el marco de 16px. La GUI es de una
    # sola página, así que .nicegui-content siempre es el contenedor del shell.
    # Se evalúa sobre el CSS sin comentarios: el propio comentario que documenta
    # el retiro nombra :has() y no debe disparar el ancla.
    estilos_sin_comentarios = re.sub(r"/\*.*?\*/", "", _STYLES, flags=re.DOTALL)
    assert ":has(" not in estilos_sin_comentarios, (
        "el reset del shell no debe depender de :has() (falla en navegadores viejos)"
    )
    regla = _STYLES[_STYLES.index(".nicegui-content {") :]
    regla = regla[: regla.index("}")]
    assert "padding: 0 !important;" in regla
    # Los títulos inline del shell no heredan la escala Material de Quasar
    # (h2 con line-height de 60px inflaba la cabecera del Orden de Carga).
    assert ".sc-shell :is(h1, h2, h3) { line-height: 1.25; }" in _STYLES


def test_estados_y_enlace_del_asistente_contrastan_en_enterprise_claro() -> None:
    """La tarjeta blanca no admite los tonos pálidos de Forja en los mensajes transitorios."""
    tema = "\n".join(_reglas_independientes(".sc-enterprise"))
    assert "--hoja: #fff;" in tema
    for clase in ("sc-voz-estado", "sc-voz-preparar", "sc-chat-espera"):
        regla = _regla_css(f".sc-enterprise:not(.sc-oscuro) .{clase}")
        token = re.search(r"color:\s*var\((--[\w-]+)\)", regla)
        assert token, clase
        color = re.search(rf"{token[1]}:\s*#([0-9a-fA-F]{{6}});", tema)
        assert color, clase
        canales = [n / 255 for n in bytes.fromhex(color[1])]
        r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in canales)
        luminancia = 0.2126 * r + 0.7152 * g + 0.0722 * b
        assert 1.05 / (luminancia + 0.05) >= 4.5, clase
