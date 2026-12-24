"""Dibuja el ícono de Sky-Claw (ventana, barra de tareas y ``.exe``) desde el dragón del Panel.

Uso: ``python -m scripts.generar_icono``. Hace falta solo si cambia el dragón o el dibujo.

De 48 px para arriba es el ojo del dragón en un marco dorado. Hasta 32 px va un ojo dibujado: a ese tamaño la pintura
es una mancha.
"""

from __future__ import annotations

import pathlib

from PIL import Image, ImageDraw, ImageEnhance

ASSETS = pathlib.Path(__file__).resolve().parent.parent / "sky_claw" / "app" / "gui" / "assets"
TAMANOS = (16, 20, 24, 32, 48, 64, 128, 256)

ORO = "#D8B45F"

#: Se dibuja más grande y se achica: así los bordes salen suaves.
_SUPERMUESTREO = 8

#: Las formas van en unidades de 64 por lado, para cualquier tamaño.
Punto = tuple[float, float]


def _octogono(margen: float, chaflan: float) -> list[Punto]:
    """Cuadrado con las esquinas cortadas."""
    lejos, corte = 64 - margen, margen + chaflan
    cierre = 64 - corte
    return [
        (corte, margen),
        (cierre, margen),
        (lejos, corte),
        (lejos, cierre),
        (cierre, lejos),
        (corte, lejos),
        (margen, cierre),
        (margen, corte),
    ]


def _curva(a: Punto, b: Punto, c: Punto, d: Punto) -> list[Punto]:
    """Puntos de una Bézier cúbica de ``a`` a ``d``: la ``C`` de un SVG."""

    def en(t: float, eje: int) -> float:
        u = 1 - t
        return u**3 * a[eje] + 3 * u**2 * t * b[eje] + 3 * u * t**2 * c[eje] + t**3 * d[eje]

    return [(en(i / 48, 0), en(i / 48, 1)) for i in range(49)]


def _contorno(cuadro: Image.Image, puntos: list[Punto]) -> list[Punto]:
    escala = cuadro.width / 64
    return [(x * escala, y * escala) for x, y in puntos]


def _forma(cuadro: Image.Image, puntos: list[Punto], relleno: str, borde: str = "", grosor: float = 0) -> None:
    pincel, contorno = ImageDraw.Draw(cuadro), _contorno(cuadro, puntos)
    pincel.polygon(contorno, fill=relleno)
    if borde:
        # Los dos primeros puntos se repiten para que la línea no quede cortada donde se cierra.
        pincel.line([*contorno, *contorno[:2]], fill=borde, width=round(grosor * cuadro.width / 64), joint="curve")


def _ojo_dibujado(cuadro: Image.Image, lado: int) -> None:
    # En 16 px el marco ocupa un píxel justo y el ojo va sin borde. Es el cuadro que el navegador le da al escritorio
    # para la ventana: en la barra de tareas se ve agrandado.
    chico = lado == 16
    _forma(cuadro, _octogono(2, 14 if chico else 13), "#1B1D1F", ORO, 4 if chico else 3)
    ojo = _curva((8, 33), (18, 18), (40, 14), (57, 24)) + _curva((57, 24), (50, 42), (28, 50), (8, 33))
    _forma(cuadro, ojo, "#F5962F", "" if chico else "#F6D48A", 2.5)
    pupila = _curva((36, 18.5), (40, 26), (39, 36), (33, 43.5)) + _curva((33, 43.5), (29, 36), (30, 26), (36, 18.5))
    _forma(cuadro, pupila, "#17120A")


def _ojo_pintado(cuadro: Image.Image, lado: int) -> None:
    if lado == 48:  # más cerca y con el marco más grueso, para que se lea
        _forma(cuadro, _octogono(0.5, 13.5), ORO)
        interior, (x, y, radio), color, contraste = _octogono(4.6, 11.8), (918, 350, 112), 1.15, 1.12
    else:
        _forma(cuadro, _octogono(0.5, 13.5), "#5A4620")
        _forma(cuadro, _octogono(1.1, 13.2), ORO)
        _forma(cuadro, _octogono(3.3, 12.3), "#4A3A1C")
        interior, (x, y, radio), color, contraste = _octogono(3.9, 12), (930, 338, 172), 1.12, 1.10
    with Image.open(ASSETS / "dragon_hero_bg.jpg") as dragon:
        # El recorte está medido sobre 1168 px de ancho: así sirve también con la pintura en más resolución.
        escala = dragon.width / 1168
        ojo = dragon.crop(((x - radio) * escala, (y - radio) * escala, (x + radio) * escala, (y + radio) * escala))
    ojo = ImageEnhance.Contrast(ImageEnhance.Color(ojo).enhance(color)).enhance(contraste)
    mascara = Image.new("L", cuadro.size)
    ImageDraw.Draw(mascara).polygon(_contorno(cuadro, interior), fill=255)
    cuadro.paste(ojo.resize(cuadro.size, Image.Resampling.LANCZOS), mask=mascara)


def _dibujar(lado: int) -> Image.Image:
    cuadro = Image.new("RGBA", (lado * _SUPERMUESTREO, lado * _SUPERMUESTREO))
    (_ojo_pintado if lado >= 48 else _ojo_dibujado)(cuadro, lado)
    return cuadro.resize((lado, lado), Image.Resampling.LANCZOS)


def guardar(destino: pathlib.Path) -> None:
    *menores, mayor = [_dibujar(lado) for lado in TAMANOS]
    # Pillow descarta los tamaños mayores que la imagen que guarda: por eso va la más grande.
    mayor.save(destino, format="ICO", sizes=[(lado, lado) for lado in TAMANOS], append_images=menores)


if __name__ == "__main__":
    guardar(ASSETS / "sky_claw.ico")
