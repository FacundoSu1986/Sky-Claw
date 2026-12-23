"""El ícono de Sky-Claw: el mismo en el ``.exe`` y en la ventana.

La ventana es un Edge o un Chrome en modo aplicación, que toma del ``favicon`` el ícono del título y de la barra de
tareas. El Explorador y los accesos directos lo sacan del ``.exe``. El origen del dibujo se declara con el resto del
arte: lo ancla ``test_inventario_y_reconciliacion_sbom.py``.
"""

from __future__ import annotations

import ast
import pathlib

from PIL import Image

from scripts import generar_icono
from sky_claw.app.gui import sky_claw_gui

RAIZ = pathlib.Path(__file__).resolve().parent.parent
ASSETS = RAIZ / "sky_claw" / "app" / "gui" / "assets"

#: 16 a 32 px: título y barra de tareas según el zoom de Windows. 48 y 256 px: escritorio y vistas del Explorador.
TAMANOS = {(lado, lado) for lado in (16, 20, 24, 32, 48, 64, 128, 256)}


def _icono_del_exe() -> pathlib.Path:
    """El ``icon=`` del ``.spec``. PyInstaller resuelve una ruta relativa desde la carpeta del propio ``.spec``."""
    arbol = ast.parse((RAIZ / "sky_claw.spec").read_text(encoding="utf-8"))
    (exe,) = [n for n in ast.walk(arbol) if isinstance(n, ast.Call) and ast.unparse(n.func) == "EXE"]
    return RAIZ / next(ast.literal_eval(k.value) for k in exe.keywords if k.arg == "icon")


def test_el_exe_y_la_ventana_llevan_el_mismo_icono() -> None:
    assert _icono_del_exe() == sky_claw_gui.RUTA_ICONO == ASSETS / "sky_claw.ico"
    with Image.open(sky_claw_gui.RUTA_ICONO) as icono:
        assert icono.info["sizes"] == TAMANOS


def test_el_script_vuelve_a_generar_el_icono(tmp_path: pathlib.Path) -> None:
    destino = tmp_path / "icono.ico"

    generar_icono.guardar(destino)

    with Image.open(destino) as icono:
        assert icono.info["sizes"] == TAMANOS
        for ancho, alto in TAMANOS:
            cuadro = icono.ico.getimage((ancho, alto)).convert("RGBA")
            assert cuadro.getpixel((0, 0))[3] < 128, f"{ancho} px: la esquina tendría que ser transparente"
            assert cuadro.getpixel((ancho // 2, alto // 2))[3] == 255, f"{ancho} px: el centro está vacío"
