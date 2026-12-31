"""Ornamentos de la Forja del Draconato: piezas HTML/SVG puras, sin ``ui.*``.

Seams puros a propósito: el shell (``views/forge_dashboard.py``) calla varios códigos de mypy y
este módulo no, así que lo que se arma acá se chequea entero; no toca el event loop ni el store. Todo ornamento es
decorativo: ``aria-hidden``, sin capturar clicks, sin ``id`` (el wizard es overlay sobre el
dashboard y dos instancias convivirían en el mismo DOM) y sin animación (la familia de
movimiento del tema está congelada en ``tests/test_gui_theme_contracts.py``).
Anclas: ``tests/test_gui_ornamentos.py``.
"""

from __future__ import annotations

import html
import re

_BORDE = re.compile(r"border-color:\s*([^;]+);")
_RGBA = re.compile(r"^rgba\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*[\d.]+\s*\)$")

#: Emblema de cada tarjeta del Panel, en grilla de 48 × 48. Las piezas no fijan color: nombran su tinta y
#: styles.css (§16) la deriva de ``--sc-tono``. Relleno: ``l`` luz, ``m`` medio, ``s`` sombra, ``n`` hueco, ``b`` brasa y
#: ``w`` blanco caliente. Trazo: las mismas con ``t`` adelante, ``cn`` (contorno) y ``h`` (rayado). Por eso un dibujo sirve
#: normal, en hierro frío (sin instalar) y al rojo (corriendo). La procedencia está en THIRD_PARTY_NOTICES.md §7.
EMBLEMAS: dict[str, str] = {
    # Escudo de guardia: cada mod monta guardia sobre Tamriel.
    "mods": (
        '<circle class="m" cx="24" cy="24" r="22"/>'
        '<path class="tl" d="M8.9 34.7A18.6 18.6 0 0 1 39.1 13.3" stroke-width="1.1"/>'
        '<path class="ts" d="M39.1 13.3A18.6 18.6 0 0 1 8.9 34.7" stroke-width="1.1"/>'
        '<circle class="n" cx="31.5" cy="6" r="0.9"/>'
        '<circle class="n" cx="42" cy="16.5" r="0.9"/>'
        '<circle class="n" cx="42" cy="31.5" r="0.9"/>'
        '<circle class="n" cx="31.5" cy="42" r="0.9"/>'
        '<circle class="n" cx="16.5" cy="42" r="0.9"/>'
        '<circle class="n" cx="6" cy="31.5" r="0.9"/>'
        '<circle class="n" cx="6" cy="16.5" r="0.9"/>'
        '<circle class="n" cx="16.5" cy="6" r="0.9"/>'
        '<circle class="n" cx="24" cy="24" r="17.8"/>'
        '<circle class="l" cx="24" cy="24" r="17.2"/>'
        '<path class="s" d="M24 24A12 12 0 0 1 20.4 7.2A17.2 17.2 0 0 1 33.4 9.6A12 12 0 0 0 24 24ZM24 24A12 12 0 0 1 40.8 20.4A17.2 17.2 0 0 1 38.4 33.4A12 12 0 0 0 24 24ZM24 24A12 12 0 0 1 27.6 40.8A17.2 17.2 0 0 1 14.6 38.4A12 12 0 0 0 24 24ZM24 24A12 12 0 0 1 7.2 27.6A17.2 17.2 0 0 1 9.6 14.6A12 12 0 0 0 24 24Z"/>'
        '<path class="h" d="M39.4 18.9L40.4 19.9M37.1 19.7L40.8 23.5M34.8 20.5L40.6 26.3M32.5 21.4L40 28.8M31.9 23.9L39.1 31.1M31.6 26.6L38 33M30.5 28.7L36.7 34.9M29 30.3L35.1 36.4M27 31.5L33.4 37.8M24.4 31.9L31.4 38.9M21.5 32.1L29.3 39.9M20.7 34.4L26.8 40.5M19.9 36.7L24 40.8M19 39L20.6 40.6"/>'
        '<circle class="n" cx="24" cy="24" r="7.5"/>'
        '<circle class="m" cx="24" cy="24" r="6.4"/>'
        '<path class="l" d="M19.2 27.4A6.4 6.4 0 0 1 28.4 19.4A8.4 8.4 0 0 0 19.2 27.4Z"/>'
        '<circle class="l" cx="23.1" cy="23.1" r="1.5"/>'
    ),
    # La pieza al rojo sobre el yunque: trabajo que espera el martillo.
    "pending": (
        '<path class="m" d="M3 20.4L14.6 21H44V24.6C38.6 25.2 34.8 28 34 32V34.6H18.6V32C18 27.8 11.4 26.6 3 20.4Z"/>'
        '<path class="s" d="M28 21H44V24.6C38.6 25.2 34.8 28 34 32V34.6H28Z"/>'
        '<path class="h" d="M42.8 21.4L43.6 22.2M39.7 21.4L42.8 24.5M36.6 21.4L40.3 25.1M33.5 21.4L37.9 25.8M30.4 21.4L36.2 27.2M28.4 22.5L34.7 28.8M28.4 25.6L33.8 31.1M28.4 28.7L33.6 34M28.4 31.8L30.8 34.2"/>'
        '<path class="l" d="M3 20.4L15 17.4H44V21H14.6Z"/>'
        '<path class="l" d="M14.6 34.6H37.6L41.4 39.4H10.8Z"/>'
        '<path class="s" d="M10.8 39.4H41.4V43.4H10.8Z"/>'
        '<path class="b" d="M17.4 12H39.6V17.4H17.4Z"/>'
        '<path class="w" d="M17.4 12L20.2 8.8H36.8L39.6 12Z"/>'
        '<path class="b" d="M22.6 2.4L24 4.6L22.6 6.8L21.2 4.6ZM29.6 0.8L30.7 2.6L29.6 4.4L28.5 2.6ZM35.2 3L36.2 4.7L35.2 6.4L34.2 4.7Z"/>'
    ),
    # Dos hachas que chocan; la chispa marca el punto en disputa.
    "conflicts": (
        '<g transform="matrix(-1 0 0 1 48 0) rotate(36 24 26)">'
        '<path class="s" d="M22.5 4.6H25.5V45.6L24 47L22.5 45.6Z"/>'
        '<path class="n" d="M25.5 7.4L27 7.4V18.4H25.5Z"/>'
        '<path class="m" d="M22 7.6H27L34.4 3.6C37.6 9 37.4 16.4 33 22.6C31.8 18.8 29.8 17.4 27 17H22Z"/>'
        '<path class="l" d="M34.4 3.6C37.6 9 37.4 16.4 33 22.6C32.6 21.4 32.2 20.4 31.6 19.6C34.2 14.6 34.2 9.6 32.2 4.8Z"/>'
        '<path class="l" d="M22 7.6H27L30.2 5.9L30.6 7.6L27.4 9.2H22Z"/>'
        '<path class="n" d="M22.5 24H25.5V25.4H22.5ZM22.5 27.4H25.5V28.8H22.5ZM22.5 30.8H25.5V32.2H22.5Z"/>'
        "</g>"
        '<g transform="rotate(36 24 26)">'
        '<path class="m" d="M22.5 4.6H25.5V45.6L24 47L22.5 45.6Z"/>'
        '<path class="n" d="M25.5 7.4L27 7.4V18.4H25.5Z"/>'
        '<path class="m" d="M22 7.6H27L34.4 3.6C37.6 9 37.4 16.4 33 22.6C31.8 18.8 29.8 17.4 27 17H22Z"/>'
        '<path class="l" d="M34.4 3.6C37.6 9 37.4 16.4 33 22.6C32.6 21.4 32.2 20.4 31.6 19.6C34.2 14.6 34.2 9.6 32.2 4.8Z"/>'
        '<path class="l" d="M22 7.6H27L30.2 5.9L30.6 7.6L27.4 9.2H22Z"/>'
        '<path class="n" d="M22.5 24H25.5V25.4H22.5ZM22.5 27.4H25.5V28.8H22.5ZM22.5 30.8H25.5V32.2H22.5Z"/>'
        "</g>"
        '<path class="n" d="M24 14.6L26 20L31.4 17L28.4 22.4L34 24.4L28.4 26.4L31 31.6L26 28.8L24 34.2L22 28.8L17 31.6L19.6 26.4L14 24.4L19.6 22.4L16.8 17.2L22 20Z"/>'
        '<path class="b" d="M24 17.6L25.1 21.8L28.6 19.8L26.6 23.2L31 24.4L26.6 25.4L28.4 29L25 26.8L24 31.2L22.9 26.8L19.6 28.8L21.4 25.4L17.2 24.4L21.4 23.2L19.6 20L22.9 21.8Z"/>'
        '<path class="w" d="M24 21.2L25.6 24.4L24 27.6L22.4 24.4Z"/>'
    ),
    # Lingotes apilados: lo que ocupan los mods.
    "space": (
        '<path class="l" d="M3.8 31.6L8 27L22.8 27L18.6 31.6Z"/>'
        '<path class="m" d="M3.8 31.6L18.6 31.6L21.2 41.6L1.2 41.6Z"/>'
        '<path class="s" d="M18.6 31.6L22.8 27L25.6 36.6L21.2 41.6Z"/>'
        '<path class="n" d="M11.2 34.2L13.6 36.6L11.2 39L8.8 36.6Z"/>'
        '<path class="h" d="M22.4 28.2L23.7 30.4M21 29.6L25 36.5M19.7 31.1L23.7 38M19.5 34.6L22.4 39.6"/>'
        '<path class="l" d="M25 31.6L29.2 27L44 27L39.8 31.6Z"/>'
        '<path class="m" d="M25 31.6L39.8 31.6L42.4 41.6L22.4 41.6Z"/>'
        '<path class="s" d="M39.8 31.6L44 27L46.8 36.6L42.4 41.6Z"/>'
        '<path class="n" d="M32.4 34.2L34.8 36.6L32.4 39L30 36.6Z"/>'
        '<path class="h" d="M43.6 28.2L44.9 30.4M42.2 29.6L46.2 36.5M40.9 31.1L44.9 38M40.7 34.6L43.6 39.6"/>'
        '<path class="l" d="M14.4 17L18.6 12.4L33.4 12.4L29.2 17Z"/>'
        '<path class="m" d="M14.4 17L29.2 17L31.8 27L11.8 27Z"/>'
        '<path class="s" d="M29.2 17L33.4 12.4L36.2 22L31.8 27Z"/>'
        '<path class="n" d="M21.8 19.6L24.2 22L21.8 24.4L19.4 22Z"/>'
        '<path class="h" d="M33 13.6L34.3 15.8M31.6 15L35.6 21.9M30.3 16.5L34.3 23.4M30.1 20L33 25"/>'
    ),
    # Armero con las hojas de mayor a menor: el orden de carga.
    "loot": (
        '<path class="m" d="M2 5H46V11.4H2Z"/>'
        '<path class="l" d="M2 5H46V7H2Z"/>'
        '<path class="s" d="M2 10H46V11.4H2Z"/>'
        '<circle class="n" cx="4.6" cy="8.6" r="1.1"/>'
        '<circle class="n" cx="14.3" cy="8.6" r="1.1"/>'
        '<circle class="n" cx="24.1" cy="8.6" r="1.1"/>'
        '<circle class="n" cx="33.9" cy="8.6" r="1.1"/>'
        '<circle class="n" cx="43.4" cy="8.6" r="1.1"/>'
        '<path class="m" d="M8.2 11.4H10.6V15.8H8.2Z"/>'
        '<path class="l" d="M6.5 18.4L9.4 18.4L9.4 44.9L6.5 40.7Z"/>'
        '<path class="s" d="M9.4 18.4L12.3 18.4L12.3 40.7L9.4 44.9Z"/>'
        '<path class="l" d="M4.9 15.4H13.9L13.1 18.2H5.7Z"/>'
        '<path class="m" d="M18 11.4H20.4V15.8H18Z"/>'
        '<path class="l" d="M16.3 18.4L19.2 18.4L19.2 38.9L16.3 34.7Z"/>'
        '<path class="s" d="M19.2 18.4L22.1 18.4L22.1 34.7L19.2 38.9Z"/>'
        '<path class="l" d="M14.7 15.4H23.7L22.9 18.2H15.5Z"/>'
        '<path class="m" d="M27.8 11.4H30.2V15.8H27.8Z"/>'
        '<path class="l" d="M26.1 18.4L29 18.4L29 32.9L26.1 28.7Z"/>'
        '<path class="s" d="M29 18.4L31.9 18.4L31.9 28.7L29 32.9Z"/>'
        '<path class="l" d="M24.5 15.4H33.5L32.7 18.2H25.3Z"/>'
        '<path class="m" d="M37.6 11.4H40V15.8H37.6Z"/>'
        '<path class="l" d="M35.9 18.4L38.8 18.4L38.8 26.9L35.9 22.7Z"/>'
        '<path class="s" d="M38.8 18.4L41.7 18.4L41.7 22.7L38.8 26.9Z"/>'
        '<path class="l" d="M34.3 15.4H43.3L42.5 18.2H35.1Z"/>'
    ),
    # La raedera levanta los renglones sucios de la estela.
    "xedit": (
        '<g transform="translate(.2 .4) scale(.95)">'
        '<path class="m" d="M4 45V15.4C4 7.4 9.4 3 18.2 3S32.4 7.4 32.4 15.4V45Z"/>'
        '<path class="s" d="M26.6 5C30.4 7 32.4 10.6 32.4 15.4V45H26.6Z"/>'
        '<path class="h" d="M27 5.9L31.5 10.5M27 9L32 14.1M27 12.1L32 17.2M27 15.2L32 20.3M27 18.4L32 23.4M27 21.5L32 26.6M27 24.6L32 29.7M27 27.7L32 32.8M27 30.8L32 35.9M27 33.9L32 39M27 37L32 42.1M27 40.1L31.5 44.6M27 43.2L28.4 44.6"/>'
        '<path class="l" d="M4 45V15.4C4 7.4 9.4 3 18.2 3V5.2C10.8 5.2 6.4 8.8 6.4 15.4V45Z"/>'
        '<path class="n" d="M10 11.6H26.4V13.9H10ZM10 17H26.4V19.3H10ZM10 22.4H19V24.7H10ZM10 27.8H16V30.1H10ZM10 33.2H20V35.5H10ZM10 38.6H23V40.9H10Z"/>'
        '<g transform="translate(33.6 31.4) rotate(-52)">'
        '<path class="n" d="M-10.4 -17H10.4V-8L5 -2.4V24.4H-5V-2.4L-10.4 -8Z"/>'
        '<path class="m" d="M-8.8 -15.4H8.8V-8.6L3.4 -3H-3.4L-8.8 -8.6Z"/>'
        '<path class="s" d="M1.6 -12.6H8.8V-8.6L3.4 -3H1.6Z"/>'
        '<path class="w" d="M-8.8 -15.4H8.8V-12.8H-8.8Z"/>'
        '<path class="m" d="M-3.4 -1H3.4V22.8H-3.4Z"/>'
        '<path class="l" d="M-3.4 -1H-1V22.8H-3.4Z"/>'
        '<path class="n" d="M-3.4 3.6H3.4V5.2H-3.4ZM-3.4 7.6H3.4V9.2H-3.4ZM-3.4 11.6H3.4V13.2H-3.4Z"/>'
        "</g>"
        '<path class="b" d="M17.4 15.2L19 16.8L17.4 18.4L15.8 16.8ZM13.4 19.6L14.6 20.8L13.4 22L12.2 20.8ZM22.6 9.6L23.7 10.7L22.6 11.8L21.5 10.7Z"/>'
        "</g>"
    ),
    # Dos mitades de escudos distintos, unidas con flejes (dibujo de Gemini).
    "wrye_bash": (
        '<g transform="translate(-6.46 -7.09) scale(1.269)">'
        '<path class="m" d="M8.4 7.4 L23.4 7.4 L20.8 14.8 L24.6 22.8 L20.8 31.2 L23.4 41.6 Q10 36.4 8.4 21.4 Z"/>'
        '<path class="s" d="M26.2 7.4 L39.6 7.4 L39.6 21.4 Q38 36.4 25.8 41.6 L23.2 31.2 L27 22.8 L23.2 14.8 Z"/>'
        '<path class="tn" d="M26.8 8 L39 20.2 M30.8 8 L39 16.2 M34.8 8 L39 12.2 M24.4 10.8 L38.6 25 M25.4 17.4 L37.4 29.4 M25.6 23.2 L35.6 33.2 M24.4 27.6 L33.2 36.4 M24.6 33.4 L30.4 39.2" stroke-width="1.2"/>'
        '<polygon class="n" points="13.4 12.2 34.6 12.2 37.6 16.8 34.6 21.4 13.4 21.4 10.4 16.8"/>'
        '<polygon class="l" points="14.6 14 33.4 14 35.4 16.8 33.4 19.6 14.6 19.6 12.6 16.8"/>'
        '<circle class="n" cx="17.2" cy="16.8" r="1.4"/>'
        '<circle class="n" cx="30.8" cy="16.8" r="1.4"/>'
        '<polygon class="n" points="15 24.4 33 24.4 35.8 28.8 33 33.2 15 33.2 12.2 28.8"/>'
        '<polygon class="l" points="16.2 26.2 31.8 26.2 33.6 28.8 31.8 31.4 16.2 31.4 14.4 28.8"/>'
        '<circle class="n" cx="18.6" cy="28.8" r="1.4"/>'
        '<circle class="n" cx="29.4" cy="28.8" r="1.4"/>'
        "</g>"
    ),
    # Maniquí articulado con sus poses anteriores detrás (dibujo de Gemini).
    "pandora": (
        '<g transform="translate(-5.59 -4.31) scale(1.160)">'
        '<circle class="s" cx="21" cy="10.4" r="3.8"/>'
        '<polygon class="s" points="17.4 15.6 22.8 17 19.6 26.4 14.8 24.8"/>'
        '<polygon class="s" points="14.8 25.2 18 26.8 9.2 36.6 6.8 34.4"/>'
        '<circle class="s cn" cx="25.4" cy="10.4" r="3.8" stroke-width="1"/>'
        '<polygon class="s" points="21.8 15.6 27.2 17 24 26.4 19.2 24.8"/>'
        '<polygon class="s" points="19.2 25.2 22.4 26.8 13.6 36.6 11.2 34.4"/>'
        '<circle class="l cn" cx="30" cy="10.4" r="4" stroke-width="1.2"/>'
        '<path class="s" d="M30 6.4 A4 4 0 0 1 30 14.4 Z"/>'
        '<polygon class="l cn" points="26.2 15.4 31.8 17 28.4 26.6 23.4 25" stroke-width="1.1"/>'
        '<polygon class="m cn" points="23.4 25.6 27 27.2 18.6 36.4 15.8 34" stroke-width="1.1"/>'
        '<polygon class="m cn" points="27.8 25.2 35.6 30.2 33.8 33 26 28" stroke-width="1.1"/>'
        '<polygon class="m cn" points="33.8 31.2 36.8 32 34.4 41.6 31.4 40.8" stroke-width="1.1"/>'
        '<polygon class="s" points="31.4 39.6 37.8 41.2 37.4 43 31 41.6"/>'
        '<polygon class="l cn" points="30.8 17.4 37.8 22 36.4 24.2 29.4 19.6" stroke-width="1.1"/>'
        '<polygon class="b" points="37.4 21.6 42.4 8.6 44.2 9.6 39.8 22.8"/>'
        '<circle class="l cn" cx="26.4" cy="25.4" r="1.8" stroke-width="1.2"/>'
        '<circle class="l cn" cx="34.8" cy="31.6" r="1.8" stroke-width="1.2"/>'
        '<circle class="l cn" cx="17.6" cy="35" r="1.8" stroke-width="1.2"/>'
        "</g>"
    ),
    # La misma torre, con menos detalle cuanto más lejos.
    "dyndolod": (
        '<path class="ts" d="M22 8.6L46.4 25.4M22.4 43.6L46.4 35.6" stroke-width=".9" stroke-dasharray="1.6 2.2"/>'
        '<path class="s" d="M39.6 27.2H41V26H42.6V27.2H45V35.6H39.6Z"/>'
        '<path class="m" d="M25.6 21.6H30V39.6H25Z"/>'
        '<path class="s" d="M30 21.6H34.4L35 38.4L30 39.6Z"/>'
        '<path class="m" d="M24.4 21.6V15.8H26.8V17.8H28.8V15.8H31.4V17.8H33.4V15.8H35.6V21.6Z"/>'
        '<path class="l" d="M4.4 17.6H12.4V44L3 42Z"/>'
        '<path class="s" d="M12.4 17.6L18.6 17.6L20 42L12.4 44Z"/>'
        '<path class="h" d="M17.4 18L18.3 18.9M14.3 18L18.5 22.2M12.8 19.5L18.7 25.5M12.8 22.6L18.9 28.8M12.8 25.8L19.1 32.1M12.8 28.9L19.3 35.4M12.8 32L19.5 38.7M12.8 35.1L19.4 41.7M12.8 38.2L16.9 42.4M12.8 41.3L14.5 43"/>'
        '<path class="m" d="M2 17.6V5.6H6V9H9.6V5.6H13.8V9H17.4V5.6H21.4V17.6Z"/>'
        '<path class="l" d="M2 17.6V5.6H6V7H3.6V15.8H21.4V17.6Z"/>'
        '<path class="tn" d="M4 23.6H12.4M3.8 29.8H12.4M3.4 36H12.4M8.2 17.6V23.6M6 23.6V29.8M10 29.8V36M6.4 36V42.6" stroke-width=".9"/>'
        '<path class="n" d="M14.2 44V36.6C14.2 34.4 17.6 34.2 17.8 36.4L18 43ZM15 24.6H17.2V29.4H15Z"/>'
    ),
    # La coraza a medida.
    "bodyslide": (
        '<path class="m" d="M13.4 5.8C6.8 6.6 2.6 10.6 1.6 17L11 19C10.2 14.2 11 9.6 13.4 5.8Z"/>'
        '<path class="l" d="M13.4 5.8C6.8 6.6 2.6 10.6 1.6 17L3.8 17.4C5 12.4 8 9 12 8.4Z"/>'
        '<path class="m" d="M1.6 18.6L11.4 20.6L11.8 24.4L3.4 22.6Z"/>'
        '<path class="s" d="M34.6 5.8C41.2 6.6 45.4 10.6 46.4 17L37 19C37.8 14.2 37 9.6 34.6 5.8Z"/>'
        '<path class="s" d="M46.4 18.6L36.6 20.6L36.2 24.4L44.6 22.6Z"/>'
        '<path class="l" d="M24 9.4C20.8 9.4 18.4 7.8 17 5L12.6 7.2C11.4 12 11.6 17 12.8 21C13 26 13.8 29.6 15 33L24 36Z"/>'
        '<path class="s" d="M24 9.4C27.2 9.4 29.6 7.8 31 5L35.4 7.2C36.6 12 36.4 17 35.2 21C35 26 34.2 29.6 33 33L24 36Z"/>'
        '<path class="h" d="M33 6.1L35.6 8.7M30.3 6.6L36.2 12.5M28.9 8.3L35.8 15.2M26.8 9.3L35.3 17.8M24.4 10L34.9 20.5M24.4 13.1L34.7 23.4M24.4 16.2L34.5 26.3M24.4 19.3L33.8 28.7M24.4 22.4L33.1 31.1M24.4 25.5L31.8 32.9M24.4 28.6L29.4 33.7M24.4 31.7L27.1 34.5M24.4 34.8L24.8 35.3"/>'
        '<path class="tn" d="M12.8 20.4C16 24.2 21 24.2 24 21.2C27 24.2 32 24.2 35.2 20.4" stroke-width="1.5"/>'
        '<path class="tn" d="M14 27.2L24 30.2L34 27.2" stroke-width="1.1"/>'
        '<path class="tl" d="M24 10.4V29.6" stroke-width=".9"/>'
        '<path class="n" d="M13.6 31.6L24 35L34.4 31.6L35.4 37L24 40.6L12.6 37Z"/>'
        '<path class="m" d="M14.8 33.2L24 36.2L33.2 33.2L34 36.2L24 39.4L14 36.2Z"/>'
        '<path class="l" d="M24 34.8L26.6 37.4L24 40L21.4 37.4Z"/>'
        '<path class="l" d="M12.8 38.2L18.6 40L17.2 47L8.6 44.2Z"/>'
        '<path class="m" d="M19.8 40.4L24 41.8L28.2 40.4L28.8 47L24 48L19.2 47Z"/>'
        '<path class="s" d="M35.2 38.2L29.4 40L30.8 47L39.4 44.2Z"/>'
    ),
    # El engranaje del juego y otro que se le suma.
    "skse": (
        '<path class="m" d="M18.2 14.2L19.4 10L24.4 10.7L24.3 15.1L27.4 16.7L31 14.2L34.3 17.9L31.4 21.3L32.7 24.5L37.1 24.9L37.3 29.9L33 30.6L31.9 33.9L35 37L31.9 40.9L28.1 38.7L25.2 40.5L25.6 44.9L20.7 46L19.2 41.8L15.8 41.3L13.2 44.9L8.8 42.6L10.4 38.4L8.1 35.9L3.8 37L1.9 32.4L5.8 30.2L5.7 26.7L1.7 24.9L3.2 20.1L7.5 20.9L9.7 18.2L7.8 14.2L12.1 11.6L14.9 15Z"/>'
        '<path class="tl" d="M8 24.2A12 12 0 0 1 28 19.6" stroke-width="2.2"/>'
        '<path class="s" d="M30.7 21.5L31.6 23.6L32.2 25.7L32.4 28L32.2 30.3L31.6 32.4L30.7 34.5L29.4 36.4L27.8 38L25.9 39.3L23.8 40.2L21.7 40.8L19.4 41L17.1 40.8L15 40.2L12.9 39.3L11 38L13.6 34.9L14.9 35.8L16.3 36.5L17.8 36.9L19.4 37L21 36.9L22.5 36.5L23.9 35.8L25.2 34.9L26.3 33.8L27.2 32.5L27.9 31.1L28.3 29.6L28.4 28L28.3 26.4L27.9 24.9L27.2 23.5Z"/>'
        '<path class="h" d="M30.1 22.4L31.4 23.6M28.3 23.4L32 27.1M28.5 26.4L31.9 29.8M28.7 29.4L31.3 32M28.1 31.7L30.4 34M27.1 33.5L29.3 35.6M25.8 35L27.9 37.1M24.1 36.2L26.3 38.4M22.1 37L24.5 39.4M19.6 37.3L22.4 40.1M15.9 36.5L20 40.6M13 36.4L17.1 40.5M11.7 37.9L12.8 39"/>'
        '<circle class="n" cx="19.4" cy="28" r="7.6"/>'
        '<path class="b" d="M19.4 21.6C20.4 24 23.8 25.4 23.8 29.2C23.8 32 21.9 33.9 19.4 33.9C16.9 33.9 15 32 15 29.2C15 27.4 16.2 26.6 16.8 25C17.8 25.6 18 26.4 18.2 27C19.2 25.6 19.6 23.6 19.4 21.6Z"/>'
        '<path class="w" d="M19.6 28C20.6 29.2 21.6 30 21.4 31.4C21.2 32.6 20.4 33 19.4 33C18.4 33 17.6 32.4 17.6 31.4C17.6 30.2 19.2 29.6 19.6 28Z"/>'
        '<path class="n" d="M38.1 3.8L39.1 0.8L42.6 1.7L42 4.8L43.8 6.3L46.8 5.2L48.3 8.5L45.5 10L45.5 12.3L48.2 13.9L46.5 17.2L43.6 15.9L41.8 17.3L42.2 20.5L38.7 21.2L37.8 18.2L35.6 17.6L33.4 19.9L30.6 17.6L32.4 15L31.5 12.9L28.3 12.6L28.4 9L31.5 8.8L32.6 6.8L30.9 4.1L33.7 1.9L35.8 4.3Z"/>'
        '<path class="l" d="M38.2 5.2L39 2.2L42 3L41.3 6L42.8 7.2L45.6 6L46.9 8.8L44.1 10.2L44.1 12L46.8 13.5L45.4 16.3L42.6 15L41.1 16.1L41.7 19.2L38.6 19.8L37.9 16.8L36.1 16.3L34.1 18.7L31.7 16.7L33.6 14.2L32.8 12.5L29.7 12.4L29.8 9.3L32.9 9.2L33.7 7.6L31.9 5.1L34.4 3.2L36.3 5.6Z"/>'
        '<circle class="n" cx="38.4" cy="11" r="2.7"/>'
    ),
    # Un cristal tallado que abre la luz.
    "community_shaders": (
        '<path class="tl" d="M0.6 31L15 23" stroke-width="2.6"/>'
        '<path class="tl" d="M34 16.6L47.4 6.8" stroke-width="2.4"/>'
        '<path class="tm" d="M35 21.8L47.8 20" stroke-width="2.4"/>'
        '<path class="tb" d="M34 27.6L47.4 34.4" stroke-width="2.4"/>'
        '<path class="l" d="M24 1.6L13 13L19.2 16.4Z"/>'
        '<path class="m" d="M24 1.6L19.2 16.4H28.8Z"/>'
        '<path class="s" d="M24 1.6L28.8 16.4L35 13Z"/>'
        '<path class="m" d="M13 13V31.4L19.2 28.6V16.4Z"/>'
        '<path class="l" d="M19.2 16.4H28.8V28.6H19.2Z"/>'
        '<path class="s" d="M28.8 16.4L35 13L35 31.4L28.8 28.6Z"/>'
        '<path class="h" d="M32.8 14.8L34.6 16.7M31 15.7L34.6 19.4M29.3 16.7L34.6 22.1M29.2 19.2L34.6 24.7M29.2 21.9L34.6 27.4M29.2 24.6L34.6 30.1M29.2 27.3L31.5 29.6"/>'
        '<path class="m" d="M24 46.4L13 31.4L19.2 28.6Z"/>'
        '<path class="s" d="M24 46.4L19.2 28.6H28.8Z"/>'
        '<path class="n" d="M24 46.4L28.8 28.6L35 31.4Z"/>'
        '<path class="w" d="M20.6 17.8H23.4L20.6 24.6Z"/>'
    ),
    # Arcón con herrajes y cerradura (dibujo de Gemini).
    "cofre": (
        '<g transform="translate(-5.59 -6.82) scale(1.233)">'
        '<path class="m" d="M6.4 22.4 L6.4 17.4 Q6.4 9.8 14 9.8 L34 9.8 Q41.6 9.8 41.6 17.4 L41.6 22.4 Z"/>'
        '<path class="l" d="M6.4 22.4 L6.4 17.4 Q6.4 9.8 14 9.8 L16.2 9.8 L16.2 22.4 Z"/>'
        '<polygon class="l cn" points="12.2 9.8 15.8 9.8 15.8 22.4 12.2 22.4" stroke-width="1.2"/>'
        '<polygon class="l cn" points="32.2 9.8 35.8 9.8 35.8 22.4 32.2 22.4" stroke-width="1.2"/>'
        '<polygon class="s" points="7.4 23.8 40.6 23.8 40.6 40.4 7.4 40.4"/>'
        '<path class="tn" d="M7.4 27.8 L40.6 27.8 M7.4 32 L40.6 32 M7.4 36.2 L40.6 36.2" stroke-width="1.3"/>'
        '<polygon class="m" points="7.4 23.8 40.6 23.8 40.6 26 7.4 26"/>'
        '<polygon class="m" points="7.4 38.4 40.6 38.4 40.6 40.8 7.4 40.8"/>'
        '<polygon class="m" points="12.4 23.8 15.8 23.8 15.8 40.8 12.4 40.8"/>'
        '<polygon class="m" points="32.2 23.8 35.6 23.8 35.6 40.8 32.2 40.8"/>'
        '<polygon class="n" points="19 19.4 29 19.4 29 29.4 24 33.6 19 29.4"/>'
        '<polygon class="l" points="20.6 21 27.4 21 27.4 28.6 24 31.6 20.6 28.6"/>'
        '<circle class="n" cx="24" cy="24.6" r="1.8"/>'
        '<polygon class="n" points="23 25.6 25 25.6 25.4 29.4 22.6 29.4"/>'
        "</g>"
    ),
    # El cuervo consejero del Asistente Arcano (dibujo de Gemini, retocado).
    "cuervo": (
        '<path class="n" d="M10.4 7.6L17.6 4.2L25.6 6L32.2 8.2L38.6 10.8L43 14.2L46.2 20.4L41.4 20.2L34 20.4L28 20.6L32 26.4L27.4 25.8L30.8 33L25.6 31.4L27.4 40L22.4 37L21.6 45.4L17.2 40.8L14 46L11.4 41L6.2 44.2L6.6 38L1.6 39.4L4.2 32.6L1.4 31.4L4 25.4L2.6 22.8L5.6 18.4L6 13.4Z"/>'
        '<path class="l" d="M11 8.7L17.7 5.5L25.4 7.2L24 9.2L17.9 7.8L12.1 10.5Z"/>'
        '<path class="l" d="M30.4 9L38 12L41.8 14.9L44.5 19L41.2 16.1L37.5 13.5L30.2 10.6Z"/>'
        '<path class="m" d="M13 10.7L18 9.1L23.8 10.5L22.6 11.9L18.2 10.9L14.2 12.5Z"/>'
        '<path class="m" d="M30 11.8L37.1 14.7L40.7 17.1L42.6 18.6L36.7 16L29.7 13.1Z"/>'
        '<path class="l" d="M9.8 9.6L7.2 13.8L6.8 18.4L4.2 22.6L8.2 19.8L9.8 14.6L11.4 11.4Z"/>'
        '<path class="l" d="M5.9 22.9L5.3 26.4L3 30.8L7.2 28.2L8.4 24.2L8.6 20.8Z"/>'
        '<path class="l" d="M5.5 30.7L5.6 33.6L3.4 37.8L7.4 35.6L8.4 31.8L8.4 28.6Z"/>'
        '<path class="m" d="M12.6 12L11 15.2L10.4 19.4L8.8 24L12.4 20.6L12.8 17.2L14.2 13.8Z"/>'
        '<path class="m" d="M10.4 24.2L9.8 28L9.4 32.6L8 38L11 34.6L11.4 28L12 22.2Z"/>'
        '<path class="m" d="M9.4 38L8.2 42L11 39.6L10.8 36.2Z"/>'
        '<path class="s" d="M15.2 13.8L18.2 12.4L20 16L25.6 17L26.4 19.2L22.8 22.2L13.8 21.8L13.4 18.4Z"/>'
        '<path class="s" d="M25.4 8L31 9.8L28.2 11.2L30.4 12.6L27.2 13.6L28.6 15.4L25.2 14.8L24.2 10.8Z"/>'
        '<path class="s" d="M29.4 14.4L36.2 17.1L41.4 19L35.4 18.2L28 16.8Z"/>'
        '<path class="s" d="M27.2 18L34.4 19L40 19.6L34 19.8L27.9 19.9Z"/>'
        '<path class="s" d="M13 23.2L22.8 23.6L24.2 30.2L21 37.8L17.2 39.2L14 43L12.2 38.6L12.2 28.2Z"/>'
        '<path class="s" d="M24.6 21.4L29.8 25.4L25.6 24.8L23.8 22.8Z"/>'
        '<path class="s" d="M24.4 26L29 31.4L25.2 30.2L24 27.4Z"/>'
        '<path class="s" d="M24.2 32.2L26.2 38.2L22.2 35.8L23.2 33.2Z"/>'
        '<path class="s" d="M20.6 39.2L20.8 43.2L18 40.2Z"/>'
        '<path class="tn" stroke-width="1.15" d="M20.8 24.2L24 27.4M16.8 24.2L23.8 31.2M13.4 24.8L22.6 34M13.1 28.6L21 36.5M13.1 32.6L18.8 38.3"/>'
        '<ellipse class="b" cx="22.5" cy="14" rx="1.9" ry="1.5"/>'
        '<circle class="w" cx="22" cy="13.5" r=".65"/>'
    ),
    # El martillo de «PREPARAR JUEGO».
    "martillo": (
        '<g transform="rotate(38 24 24)">'
        '<path class="m" d="M20.6 17H27.4V47H20.6Z"/>'
        '<path class="s" d="M24.4 17H27.4V47H24.4Z"/>'
        '<path class="m" d="M9.6 4.6H38.4V18.4H9.6Z"/>'
        '<path class="l" d="M9.6 4.6H38.4L36.4 7.6H11.6Z"/>'
        '<path class="s" d="M38.4 3H44V20H38.4Z"/>'
        '<path class="s" d="M9.6 4.6L3 9V14L9.6 18.4Z"/>'
        '<path class="n" d="M20.6 19.6H27.4V21.8H20.6Z"/>'
        "</g>"
    ),
}


def emblema_html(clave: str, lado: int) -> str:
    """El emblema ``clave`` a ``lado`` píxeles. Es el único que emite SVG: todo dibujo del catálogo pasa por acá."""
    return (
        f'<svg class="sc-emblema" data-motivo="{clave}" viewBox="0 0 48 48" width="{lado}" height="{lado}" aria-hidden="true">'
        f"{EMBLEMAS[clave]}</svg>"
    )


def medallon_html(clave: str, opacidad: str = "1", lado: int = 74) -> str:
    """Medallón redondo con el emblema de una tarjeta; el tono lo hereda de ella (``--sc-tono``).

    ``opacidad`` es el ``deco_opacity`` del estado (``_RITUAL_STATE_STYLE``): la atenuación de un
    ritual no listo va sólo a lo decorativo, nunca al texto de la tarjeta.
    """
    return (
        f'<span class="sc-medallon" aria-hidden="true" style="width:{lado}px; height:{lado}px;'
        f' opacity:{html.escape(opacidad, quote=True)};">{emblema_html(clave, round(lado * 0.63))}</span>'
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
