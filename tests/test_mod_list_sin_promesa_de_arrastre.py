"""P18 del rig MVP (10/12/2026): la pantalla de Mods prometía «Arrastra un archivo .zip o .7z
aquí para instalar uno», pero ningún elemento de la GUI recibe un archivo soltado: el navegador
se quedaba con el archivo y Sky-Claw no hacía nada.

La propiedad: *la GUI no ofrece arrastrar archivos mientras no haya un receptor*. Hasta que
exista (con el mismo HITL y la misma frontera de rutas que ``install_mod_from_archive``), el
estado vacío dice cómo se instala de verdad.
"""

from __future__ import annotations

import ast
import pathlib
import re

VISTAS = pathlib.Path(__file__).resolve().parents[1] / "sky_claw" / "app" / "gui"


def _receptores_de_archivos(texto: str) -> bool:
    return bool(re.search(r"ui\.upload\(|['\"]drop['\"]|dragover", texto))


def _textos_que_prometen_arrastrar(texto: str) -> list[str]:
    """Cadenas del código (lo que ve el usuario, no comentarios) que ofrecen soltar un archivo."""
    return [
        nodo.value
        for nodo in ast.walk(ast.parse(texto))
        if isinstance(nodo, ast.Constant)
        and isinstance(nodo.value, str)
        and re.search(r"\barrastr|\bdrag(?:\b|ging|ged)|\bdrop\b|\bsolt[aá]", nodo.value, re.IGNORECASE)
        and re.search(r"archivo|\.zip|\.7z|file", nodo.value, re.IGNORECASE)
    ]


def test_ninguna_vista_promete_arrastrar_archivos_sin_un_receptor() -> None:
    promesas = []
    for archivo in VISTAS.rglob("*.py"):
        texto = archivo.read_text(encoding="utf-8")
        if _textos_que_prometen_arrastrar(texto) and not _receptores_de_archivos(texto):
            promesas.append(archivo.relative_to(VISTAS).as_posix())
    assert promesas == []


def test_el_detector_ve_la_promesa_vieja() -> None:
    # Control del detector: el texto que engañó en el rig lo tiene que encontrar.
    viejo = 'x = "No hay mods instalados todavía. Arrastra un archivo .zip o .7z aquí para instalar uno."'
    assert _textos_que_prometen_arrastrar(viejo)


def test_el_estado_vacio_de_mods_dice_como_instalar() -> None:
    texto = (VISTAS / "views" / "mod_list.py").read_text(encoding="utf-8")
    assert "Asistente" in texto
