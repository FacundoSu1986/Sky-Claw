"""NP-D2. Corte de aceptación por puntaje: se deriva con una secuencia fija y se mide aparte."""

from __future__ import annotations

import ast
import random
from pathlib import Path

import pytest

from sky_claw.local.native_parallax import gates
from sky_claw.local.native_parallax.experiments import seleccion
from sky_claw.local.native_parallax.experiments.seleccion import Caso, Limites, derivar_corte, evaluar

LIMITES = Limites(confianza=0.95, error_maximo=0.05, revision_maxima=0.15)


def _casos(puntajes: list[float], malos: set[int] = frozenset()) -> list[Caso]:
    return [Caso(f"m{i}", p, i in malos) for i, p in enumerate(puntajes)]


def test_58_aciertos_no_alcanzan_y_59_si() -> None:
    # Con cero errores la cota de Clopper-Pearson baja del 5 % recién con 59 casos.
    assert derivar_corte(_casos([0.1] * 58), rejilla=[0.2], limites=LIMITES) is None
    assert derivar_corte(_casos([0.1] * 59), rejilla=[0.2], limites=LIMITES) == 0.2


def test_la_secuencia_se_detiene_en_el_primer_corte_que_falla() -> None:
    # 100 buenos, 20 malos y 2000 buenos. El último corte cumple por sí solo, pero está detrás de uno que falla.
    casos = _casos([0.1] * 100 + [0.2] * 20 + [0.3] * 2000, malos=set(range(100, 120)))
    assert gates.cota_superior_binomial(20, 2120, 0.95) < 0.05
    assert derivar_corte(casos, rejilla=[0.1, 0.2, 0.3], limites=LIMITES) == 0.1


def test_el_primer_corte_sin_evidencia_termina_la_secuencia() -> None:
    casos = _casos([0.1] * 10 + [0.2] * 200)
    assert derivar_corte(casos, rejilla=[0.1, 0.2], limites=LIMITES) is None
    assert derivar_corte(casos, rejilla=[0.2], limites=LIMITES) == 0.2


@pytest.mark.parametrize("rejilla", [[], [0.2, 0.1], [0.1, 0.1], [float("nan")], [float("inf")]])
def test_rejilla_invalida(rejilla: list[float]) -> None:
    with pytest.raises(ValueError, match="rejilla"):
        derivar_corte(_casos([0.1] * 100), rejilla=rejilla, limites=LIMITES)


@pytest.mark.parametrize("puntaje", [float("nan"), float("inf"), -float("inf")])
def test_un_puntaje_no_finito_nunca_se_acepta(puntaje: float) -> None:
    casos = [*_casos([0.1] * 99), Caso("roto", puntaje, False)]
    r = evaluar(casos, corte=0.2, limites=LIMITES)
    assert (r.total, r.aceptados, r.malos_aceptados) == (100, 99, 0)


def test_identidades_repetidas_o_muestra_vacia() -> None:
    with pytest.raises(ValueError, match="repetid"):
        evaluar([Caso("a", 0.1, False), Caso("a", 0.2, False)], corte=0.3, limites=LIMITES)
    with pytest.raises(ValueError, match="vacía"):
        evaluar([], corte=0.3, limites=LIMITES)


def test_evaluar_exige_las_dos_condiciones() -> None:
    todo = evaluar(_casos([0.1] * 100), corte=0.2, limites=LIMITES)
    assert todo.cumple_error and todo.cumple_revision and todo.cumple
    # Pocos errores con demasiada revisión: no cumple aunque la cota sea buena.
    parcial = evaluar(_casos([0.1] * 100 + [0.9] * 100), corte=0.2, limites=LIMITES)
    assert parcial.revision == 0.5
    assert parcial.cumple_error and not parcial.cumple_revision and not parcial.cumple
    malos = evaluar(_casos([0.1] * 100, malos={0, 1}), corte=0.2, limites=LIMITES)
    assert malos.cota_superior == gates.cota_superior_binomial(2, 100, 0.95)
    assert not malos.cumple_error and not malos.cumple


def test_sin_aceptados_o_sin_corte_no_cumple() -> None:
    for corte in (0.05, None):
        r = evaluar(_casos([0.1] * 100), corte=corte, limites=LIMITES)
        assert (r.aceptados, r.cota_superior, r.revision, r.cumple) == (0, 1.0, 1.0, False)


def test_cota_con_seleccion_perfecta_respeta_el_presupuesto_de_revision() -> None:
    # 100 casos, 20 malos: la selección perfecta puede apartar 15 y le quedan 5 malos entre 85.
    r = evaluar(_casos([0.1] * 100, malos=set(range(20))), corte=0.2, limites=LIMITES)
    assert r.cota_ideal == gates.cota_superior_binomial(5, 85, 0.95)


@pytest.mark.parametrize(
    "campos",
    [
        {"confianza": 1.0},
        {"confianza": 0.4},
        {"error_maximo": 0.0},
        {"error_maximo": 1.0},
        {"revision_maxima": -0.1},
        {"revision_maxima": 1.1},
        {"revision_maxima": True},
        {"error_maximo": float("nan")},
    ],
)
def test_limites_invalidos(campos: dict[str, float]) -> None:
    base = {"confianza": 0.95, "error_maximo": 0.05, "revision_maxima": 0.15}
    with pytest.raises(ValueError):
        Limites(**(base | campos))


def test_la_secuencia_fija_controla_el_error_de_derivacion() -> None:
    # Riesgo verdadero 8 % en todos los cortes: aprobar alguno es un error. Debe pasar a lo sumo ~5 % de las veces.
    azar = random.Random(20261228)
    repeticiones = 300
    fallas = 0
    for _ in range(repeticiones):
        casos = [Caso(str(i), azar.random(), azar.random() < 0.08) for i in range(200)]
        fallas += derivar_corte(casos, rejilla=[0.5, 0.6, 0.7, 0.8, 0.9, 1.0], limites=LIMITES) is not None
    assert fallas / repeticiones <= 0.05


def test_no_puede_publicar_evidencia_ni_umbrales() -> None:
    arbol = ast.parse(Path(seleccion.__file__).read_text(encoding="utf-8"))
    nombres = {n.attr for n in ast.walk(arbol) if isinstance(n, ast.Attribute)}
    nombres |= {n.id for n in ast.walk(arbol) if isinstance(n, ast.Name)}
    assert not nombres & {"ValidacionContraCorpusReal", "UMBRALES_VIGENTES", "Umbrales", "Veredicto"}
    assert gates.UMBRALES_VIGENTES is None
