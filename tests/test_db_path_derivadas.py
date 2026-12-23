"""Rutas derivadas de ``--db-path`` (historial del chat y vault de credenciales).

Antes se derivaban con ``str(db_path).replace(".db", "_history.db")``: un
reemplazo de texto sobre TODA la ruta. Si un directorio contenía ".db"
(``C:/Users/yo/.db-backups/sky_claw.db``) la ruta derivada caía en un
directorio inventado, y si el archivo no terminaba en ".db" la ruta derivada
era la MISMA base del registro.

La propiedad: *la ruta derivada vive en el mismo directorio que la base y solo
cambia el nombre del archivo*. Y para el nombre por defecto da exactamente el
mismo archivo que antes, así ningún usuario pierde su historial al actualizar.
"""

from __future__ import annotations

import ast
import pathlib
import subprocess
import sys

import pytest

from sky_claw.rutas_db import SUFIJOS_DERIVADOS as SUFIJOS
from sky_claw.rutas_db import ruta_derivada_de_db


@pytest.mark.parametrize("sufijo", SUFIJOS)
def test_nombre_por_defecto_conserva_el_archivo_de_siempre(sufijo: str) -> None:
    # Compatibilidad: mod_registry.db -> mod_registry_history.db / mod_registry_vault.db
    base = pathlib.Path("datos") / "mod_registry.db"
    assert ruta_derivada_de_db(base, sufijo) == pathlib.Path("datos") / f"mod_registry{sufijo}.db"


@pytest.mark.parametrize("sufijo", SUFIJOS)
def test_directorio_con_punto_db_no_se_toca(sufijo: str) -> None:
    base = pathlib.Path("C:/Users/yo/.db-backups/sky_claw.db")
    derivada = ruta_derivada_de_db(base, sufijo)
    assert derivada.parent == base.parent
    assert derivada.name == f"sky_claw{sufijo}.db"


@pytest.mark.parametrize("sufijo", SUFIJOS)
@pytest.mark.parametrize("nombre", ["registro.sqlite", "registro", "registro.db.db"])
def test_la_derivada_nunca_es_la_misma_base(nombre: str, sufijo: str) -> None:
    base = pathlib.Path("datos") / nombre
    derivada = ruta_derivada_de_db(base, sufijo)
    assert derivada != base
    assert derivada.parent == base.parent


@pytest.mark.parametrize("sufijo", SUFIJOS)
def test_acepta_str(sufijo: str) -> None:
    assert ruta_derivada_de_db("datos/mod_registry.db", sufijo) == pathlib.Path("datos") / f"mod_registry{sufijo}.db"


def test_ningun_modulo_deriva_rutas_de_db_reemplazando_texto() -> None:
    # Ancla que enumera: recorre TODO sky_claw/ buscando `<algo>.replace(".db", ...)`.
    raiz = pathlib.Path(__file__).resolve().parent.parent / "sky_claw"
    ofensores: list[str] = []
    for archivo in sorted(raiz.rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"), filename=str(archivo))
        for nodo in ast.walk(arbol):
            if (
                isinstance(nodo, ast.Call)
                and isinstance(nodo.func, ast.Attribute)
                and nodo.func.attr == "replace"
                and nodo.args
                and isinstance(nodo.args[0], ast.Constant)
                and isinstance(nodo.args[0].value, str)
                and ".db" in nodo.args[0].value
            ):
                ofensores.append(f"{archivo.relative_to(raiz.parent)}:{nodo.lineno}")
    assert ofensores == []


def test_app_context_solo_deriva_sufijos_declarados() -> None:
    """Ancla: Stage6 valida ``SUFIJOS_DERIVADOS``; una base derivada fuera de esa lista se abriría sin validar."""
    raiz = pathlib.Path(__file__).resolve().parent.parent / "sky_claw"
    arbol = ast.parse((raiz / "app_context.py").read_text(encoding="utf-8"))
    usados = {
        ast.literal_eval(nodo.args[1])
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == "ruta_derivada_de_db"
    }
    assert usados == set(SUFIJOS)


def test_el_modulo_no_carga_config() -> None:
    # Stage6 lo importa antes de validar la base de Config.
    codigo = "import sys, sky_claw.rutas_db; sys.exit('sky_claw.config' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", codigo], check=False).returncode == 0
