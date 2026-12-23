"""Integración del escenario de laboratorio `merge-heavy` en wb315_candidate_lab y sus anclas enumerantes.

Regla de AGENTS.md («arreglar un hermano y no al otro»): la receta de un escenario la leen varios caminos
(`prepare`, `resolve_prepared`, el binding de producto). Estas pruebas anclan la propiedad del mecanismo:
  * hay UN solo lugar que deriva la receta del escenario pesado (`scenario_recipe`), y los consumidores de la matriz
    están congelados por igualdad literal: un consumidor nuevo rompe el test hasta que alguien lo revise;
  * el escenario pesado NO existe para el producto: ni la matriz validada ni `wrye_bash_binding` lo mencionan, y
    `execute`/`main` lo rechazan sin la variante instrumentada o con una corrida preparada.
"""

from __future__ import annotations

import ast
import asyncio
import copy
import hashlib
import json
import pathlib

import pytest

from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_heavy_fixture as heavy

RAIZ = pathlib.Path(__file__).resolve().parent.parent
CATALOGO = RAIZ / "tests/fixtures/wb315_ll"
PAQUETE = RAIZ / "sky_claw"


@pytest.fixture(scope="module")
def matriz() -> dict:
    return json.loads((CATALOGO / "matrix.json").read_text(encoding="utf-8"))


def _receta(matriz: dict, escenario: str) -> dict:
    return next(r for r in matriz["scenarios"] if r["scenario"] == escenario)


def test_los_cinco_escenarios_validados_no_cambian_y_el_pesado_es_solo_de_laboratorio():
    assert lab.SCENARIOS == ("merge", "delev", "delev-control", "relev", "relev-control")
    assert (*lab.SCENARIOS, heavy.HEAVY_SCENARIO) == lab.LAB_SCENARIOS


def test_la_matriz_validada_no_declara_el_escenario_pesado(matriz):
    assert heavy.HEAVY_SCENARIO not in {r["scenario"] for r in matriz["scenarios"]}


def test_la_receta_pesada_deriva_de_merge_cambiando_solo_el_plugin_base(matriz):
    derivada = lab.scenario_recipe(matriz, heavy.HEAVY_SCENARIO)
    base = _receta(matriz, "merge")
    assert derivada["scenario"] == heavy.HEAVY_SCENARIO
    assert derivada["expected_inputs"].keys() == base["expected_inputs"].keys()
    assert derivada["expected_inputs"][heavy.HEAVY_BASE_PLUGIN] == heavy.HEAVY_BASE_SHA256
    for nombre, sha in base["expected_inputs"].items():
        if nombre != heavy.HEAVY_BASE_PLUGIN:
            assert derivada["expected_inputs"][nombre] == sha
    for clave in ("baseline", "order", "sources", "prerequisites"):  # misma matriz semántica: la paridad se verificó
        assert derivada[clave] == base[clave]


def test_scenario_recipe_no_muta_la_matriz_y_devuelve_las_recetas_normales_intactas(matriz):
    antes = copy.deepcopy(matriz)
    lab.scenario_recipe(matriz, heavy.HEAVY_SCENARIO)
    assert matriz == antes
    for escenario in lab.SCENARIOS:
        assert lab.scenario_recipe(matriz, escenario) == _receta(matriz, escenario)


def test_scenario_recipe_rechaza_escenarios_desconocidos(matriz):
    with pytest.raises(ValueError, match="escenario"):
        lab.scenario_recipe(matriz, "merge-gigante")


def test_materialize_inputs_normal_copia_y_verifica_hashes(matriz, tmp_path):
    receta = lab.scenario_recipe(matriz, "merge")
    lab.materialize_inputs(CATALOGO, "merge", receta, tmp_path)
    for nombre, sha in receta["expected_inputs"].items():
        assert hashlib.sha256((tmp_path / nombre).read_bytes()).hexdigest() == sha


def test_materialize_inputs_pesado_escribe_el_plugin_base_pineado(matriz, tmp_path):
    receta = lab.scenario_recipe(matriz, heavy.HEAVY_SCENARIO)
    lab.materialize_inputs(CATALOGO, heavy.HEAVY_SCENARIO, receta, tmp_path)
    for nombre, sha in receta["expected_inputs"].items():
        assert hashlib.sha256((tmp_path / nombre).read_bytes()).hexdigest() == sha
    assert (tmp_path / heavy.HEAVY_BASE_PLUGIN).stat().st_size > 5_000_000


def test_materialize_inputs_falla_cerrado_si_el_fixture_fue_alterado(matriz, tmp_path):
    receta = copy.deepcopy(lab.scenario_recipe(matriz, "merge"))
    receta["expected_inputs"]["SkyClawFixtureA.esp"] = "0" * 64
    with pytest.raises(ValueError, match="fixture alterado"):
        lab.materialize_inputs(CATALOGO, "merge", receta, tmp_path)


def test_materialize_inputs_pesado_falla_cerrado_si_la_receta_no_lleva_el_hash_pineado(matriz, tmp_path):
    receta = copy.deepcopy(lab.scenario_recipe(matriz, heavy.HEAVY_SCENARIO))
    receta["expected_inputs"][heavy.HEAVY_BASE_PLUGIN] = "1" * 64
    with pytest.raises(ValueError, match="fixture alterado"):
        lab.materialize_inputs(CATALOGO, heavy.HEAVY_SCENARIO, receta, tmp_path)


def test_execute_rechaza_el_escenario_pesado_sin_variante_instrumentada(tmp_path):
    with pytest.raises(ValueError, match="merge-heavy"):
        asyncio.run(lab.execute(tmp_path, heavy.HEAVY_SCENARIO, "build", instrumented=False))


def test_execute_rechaza_el_escenario_pesado_con_una_corrida_preparada(tmp_path):
    with pytest.raises(ValueError, match="merge-heavy"):
        asyncio.run(
            lab.execute(
                tmp_path,
                heavy.HEAVY_SCENARIO,
                "build",
                prepared_run_id="11111111-2222-4333-8444-555555555555",
                instrumented=True,
            )
        )


def test_main_rechaza_el_escenario_pesado_sin_instrumentacion(tmp_path):
    with pytest.raises(ValueError, match="merge-heavy"):
        lab.main(["--root", str(tmp_path), "--scenario", heavy.HEAVY_SCENARIO, "--case", "build"])


def test_el_cli_acepta_el_escenario_pesado():
    args = lab.parse_args(["--root", "x", "--scenario", heavy.HEAVY_SCENARIO, "--instrument"])
    assert args.scenario == heavy.HEAVY_SCENARIO


# ----------------------------- anclas enumerantes (AST) -----------------------------


def _funciones_que_llaman(nombre: str) -> set[tuple[str, str]]:
    """(archivo, función contenedora) de cada llamada a `nombre` en todo el paquete sky_claw."""
    encontrados: set[tuple[str, str]] = set()
    for ruta in sorted(PAQUETE.rglob("*.py")):
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        for funcion in ast.walk(arbol):
            if not isinstance(funcion, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for nodo in ast.walk(funcion):
                if isinstance(nodo, ast.Call) and (
                    (isinstance(nodo.func, ast.Name) and nodo.func.id == nombre)
                    or (isinstance(nodo.func, ast.Attribute) and nodo.func.attr == nombre)
                ):
                    encontrados.add((ruta.name, funcion.name))
    return encontrados


def test_ancla_los_consumidores_de_la_matriz_de_escenarios_estan_congelados():
    # Cada lector de las recetas de la matriz. Uno nuevo debe revisarse: ¿necesita saber del escenario pesado?
    assert _funciones_que_llaman("_scenario_recipes") == {
        ("wb315_candidate_lab.py", "scenario_recipe"),
        ("wb315_candidate_lab.py", "resolve_prepared"),
        ("wb315_candidate_lab.py", "prepare"),
    }


def test_ancla_solo_el_laboratorio_y_el_generador_conocen_el_escenario_pesado():
    conocen = {
        ruta.name
        for ruta in PAQUETE.rglob("*.py")
        if any(
            marca in ruta.read_text(encoding="utf-8")
            for marca in ("merge-heavy", "HEAVY_SCENARIO", "wb315_heavy_fixture", "LAB_SCENARIOS")
        )
    }
    assert conocen == {"wb315_candidate_lab.py", "wb315_heavy_fixture.py"}


def test_ancla_el_binding_de_producto_no_importa_el_generador_pesado():
    fuente = (PAQUETE / "local/mo2/wrye_bash_binding.py").read_text(encoding="utf-8")
    assert "wb315_heavy_fixture" not in fuente and "merge-heavy" not in fuente
