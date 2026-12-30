"""Controles de CI sin ejecutar código de entrenamiento ni necesitar PyTorch."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

_RAIZ = Path(__file__).resolve().parents[1]
_INVESTIGACION = _RAIZ / "sky_claw" / "local" / "native_parallax" / "research"


def test_la_ci_bloquea_el_entrenamiento_para_todos_los_jobs() -> None:
    workflow = yaml.safe_load((_RAIZ / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    assert workflow["env"]["SKYCLAW_SIN_ENTRENAMIENTO"] == "1"


def test_cada_optimizador_y_la_orden_de_entrenar_exigen_la_guarda_antes_de_trabajar() -> None:
    """Detecta los dos cálculos, incluso el de NumPy, sin importar la dependencia opcional."""
    funciones = set()
    for archivo in _INVESTIGACION.rglob("*.py"):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for fn in ast.walk(arbol):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            llamadas = {ast.unparse(n.func) for n in ast.walk(fn) if isinstance(n, ast.Call)}
            if fn.name != "_orden_entrenar" and not any(
                c.startswith("torch.optim.")
                or c.endswith((".backward", ".fit", ".partial_fit"))
                or (archivo.name == "run_np_d2.py" and c == "np.linalg.solve")
                for c in llamadas
            ):
                continue
            funciones.add((archivo.name, fn.name))
            inicio = 1 if ast.get_docstring(fn) is not None else 0
            assert ast.unparse(fn.body[inicio]) == "exigir_entrenamiento_local()", (archivo.name, fn.name)
    assert funciones == {
        ("np_d2_red.py", "entrenar"),
        ("run_np_d2.py", "_orden_entrenar"),
        ("run_np_d2.py", "ajustar_selector"),
    }


def test_todas_las_pruebas_de_np_d2_que_invocan_entrenamiento_son_manuales() -> None:
    # El módulo de la red se salta sin torch. Comprobar las marcas también en esos runners.
    manuales = set()
    for ruta in (_RAIZ / "tests").glob("test_native_parallax_np_d2_*.py"):
        for fn in ast.parse(ruta.read_text(encoding="utf-8")).body:
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            llamadas = {ast.unparse(n.func).split(".")[-1] for n in ast.walk(fn) if isinstance(n, ast.Call)}
            if llamadas & {"entrenar", "ajustar_selector"}:
                assert "solo_entrenamiento_manual" in {ast.unparse(d) for d in fn.decorator_list}, fn.name
                manuales.add(fn.name)
    assert manuales == {
        "test_el_selector_ordena_y_su_gradiente_se_anula",
        "test_entrenar_es_reproducible_y_no_toca_los_datos",
        "test_entrenar_con_menos_materiales_que_un_lote_no_entrega_pesos_sin_entrenar",
    }


@pytest.mark.parametrize("variable", ["GITHUB_ACTIONS", "CI", "SKYCLAW_SIN_ENTRENAMIENTO"])
def test_ninguna_solicitud_local_habilita_entrenar_en_ci(variable: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from sky_claw.local.native_parallax.research import _entrenamiento as politica

    # Cada señal basta por sí sola. No quitar las protecciones del proceso real para simularlo.
    entorno = {variable: "true", "SKYCLAW_PRUEBAS_ENTRENAMIENTO": "1"}
    monkeypatch.setattr(politica, "os", SimpleNamespace(environ=entorno))
    assert politica.entrenamiento_bloqueado()
    with pytest.raises(RuntimeError, match="entrenamiento"):
        politica.exigir_entrenamiento_local()


def test_la_orden_se_bloquea_sin_cargar_torch_ni_crear_pesos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from sky_claw.local.native_parallax.research import run_np_d2 as ensayo

    monkeypatch.setenv("SKYCLAW_SIN_ENTRENAMIENTO", "1")
    monkeypatch.setitem(sys.modules, "torch", None)
    pesos = tmp_path / "pesos"
    with pytest.raises(RuntimeError, match="entrenamiento"):
        ensayo.main(["entrenar", "--datos", str(tmp_path / "sin_datos"), "--pesos", str(pesos)])
    assert not pesos.exists()


def test_el_selector_no_llega_a_leer_muestras_ni_a_ajustarse(monkeypatch: pytest.MonkeyPatch) -> None:
    from sky_claw.local.native_parallax.research import run_np_d2 as ensayo

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with pytest.raises(RuntimeError, match="entrenamiento"):
        ensayo.ajustar_selector(None, None)  # type: ignore[arg-type]  # No hay datos con los que ajustar nada.
