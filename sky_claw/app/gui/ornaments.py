"""Ornamentos de la Forja del Draconato: piezas HTML/SVG puras, sin ``ui.*``.

Seams puros a propósito: ``sky_claw.app.gui.*`` está exento de mypy, así que estas
funciones llevan tipos completos y no tocan el event loop ni el store. Todo ornamento es
decorativo: ``aria-hidden``, sin capturar clicks, sin ``id`` (el wizard es overlay sobre el
dashboard y dos instancias convivirían en el mismo DOM) y sin animación (la familia de
movimiento del tema está congelada en ``tests/test_gui_theme_contracts.py``).
Anclas: ``tests/test_gui_ornamentos.py``.
"""

from __future__ import annotations

import html
import math
import re

_BORDE = re.compile(r"border-color:\s*([^;]+);")
_RGBA = re.compile(r"^rgba\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*[\d.]+\s*\)$")


def _marcas(centro: float, cantidad: int, r_int: float, r_ext: float, cada: int, r_mayor: float) -> str:
    """Marcas radiales del anillo grabado; una de cada ``cada`` es más larga."""
    trazos = []
    for k in range(cantidad):
        angulo = math.tau * k / cantidad
        desde = r_mayor if k % cada == 0 else r_int
        x1, y1 = centro + desde * math.sin(angulo), centro - desde * math.cos(angulo)
        x2, y2 = centro + r_ext * math.sin(angulo), centro - r_ext * math.cos(angulo)
        trazos.append(f"M{x1:.2f} {y1:.2f}L{x2:.2f} {y2:.2f}")
    return "".join(trazos)


_MARCAS_MEDALLON = _marcas(28, 24, 18.3, 20.6, 6, 17.6)


def medallon_html(runa: str, tono: str, opacidad: str) -> str:
    """Medallón rúnico de las tarjetas de ritual: rombo de fondo + doble anillo de 24 marcas.

    ``opacidad`` es el ``deco_opacity`` del estado (``_RITUAL_STATE_STYLE``): la atenuación de un
    ritual no listo va sólo a lo decorativo, nunca al texto de la tarjeta.
    """
    t = html.escape(tono, quote=True)
    vertices = "".join(
        f'<circle cx="{x}" cy="{y}" r="1.3" fill="{t}"/>' for x, y in ((28, 1.2), (54.8, 28), (28, 54.8), (1.2, 28))
    )
    return (
        f'<div aria-hidden="true" style="position:relative; display:grid; place-items:center; width:56px; height:56px;'
        f' flex-shrink:0; pointer-events:none; opacity:{html.escape(opacidad, quote=True)};">'
        '<svg viewBox="0 0 56 56" width="56" height="56" fill="none" style="position:absolute; inset:0; overflow:visible;">'
        f'<path d="M28 1.2L54.8 28L28 54.8L1.2 28Z" stroke="{t}" stroke-width=".8" stroke-opacity=".55" fill="rgba(0,0,0,.28)"/>'
        '<circle cx="28" cy="28" r="21" fill="#140c06"/>'
        f'<circle cx="28" cy="28" r="21.8" stroke="{t}" stroke-width="1.5"/>'
        f'<circle cx="28" cy="28" r="17.6" stroke="{t}" stroke-width=".7" stroke-opacity=".6"/>'
        f'<path d="{_MARCAS_MEDALLON}" stroke="{t}" stroke-width=".7"/>'
        f"{vertices}</svg>"
        f"<span style=\"position:relative; font-family:'Noto Sans Runic',serif; font-size:23px; line-height:1;"
        f' color:{t}; text-shadow:0 0 9px {t}88;">{html.escape(runa)}</span></div>'
    )


def divisor_linea_html(color: str) -> str:
    """Línea de una cabecera de sección: rombo lleno + rombo hueco + filete que se desvanece.

    El dibujo vive en ``.sc-divisor-linea`` (styles.css §16), que pinta rombos y filete con el
    mismo color a través de una máscara: el rombo va opaco y el filete se desvanece desde la
    mitad. Por eso un ``rgba(...)`` pierde su alfa acá; el color de la sección se conserva.
    """
    opaco = _RGBA.sub(r"rgb(\1,\2,\3)", color.strip())
    return f'<span class="sc-divisor-linea" style="--sc-divisor-rombo:{html.escape(opaco, quote=True)};" aria-hidden="true"></span>'


def filo_de_boton(btn_style: str) -> str:
    """Custom property con el color del borde del botón, para las diagonales de su bisel.

    El bisel recorta las esquinas del borde; ``::before`` las redibuja en diagonal con
    ``--sc-btn-filo``. El color sale del ``border-color`` del estado para que la diagonal no
    desentone con el resto del filo. Sin ``border-color`` no se emite nada (queda el filo por defecto).
    """
    borde = _BORDE.search(btn_style)
    return f"--sc-btn-filo:{borde.group(1).strip()};" if borde else ""
