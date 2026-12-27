"""El ensayo reservado nunca mezcla los materiales ni publica límites por sí solo."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from itertools import product

import pytest

from sky_claw.local.native_parallax import gates
from sky_claw.local.native_parallax.bench import matsynth
from sky_claw.local.native_parallax.experiments import calibracion, revision
from sky_claw.local.native_parallax.integrate import Bordes


def _caso(i, *, p95=2.0, error=0.02, prefijo="test"):
    def h(k):
        return sha256(f"{i}:{k}".encode()).hexdigest()

    bloque = {"train": "train-00000-of-00431", "test": "test-00000-of-00008"}[prefijo]
    fuente = matsynth.Fuente(matsynth.REVISION, f"data/{bloque}.parquet", i, f"acg_prueba_{i}", h(1), h(2), h(3))
    registro = matsynth.Registro(fuente, h(4), h(5))
    med = revision.Medicion(
        fuente.material, "matsynth_1024", Bordes.PERIODICOS, False, gates.MetricasDeCalidad(p95, 1, 0.10, 1.0, 0), error
    )
    return calibracion.Observacion(registro, med)


def _preparar(casos, entrenamiento=None, **cambios):
    parametros = dict(
        cuantil=0.95, tolerancia_de_altura=0.05, signo_esperado=1, confianza=0.95, tasa_de_revision_maxima=0.15
    )
    parametros.update(cambios)
    entrenamiento = [_caso(0, prefijo="train")] if entrenamiento is None else entrenamiento
    return calibracion.Ensayo(iter(entrenamiento), (c.registro for c in casos), **parametros)


def test_una_simulacion_puede_pasar_los_numeros_sin_cambiar_la_decision_de_produccion():
    casos = [_caso(i) for i in range(1, 60)]
    ensayo = _preparar(casos)
    informe = ensayo.evaluar(reversed(casos))
    assert informe.reporte.total == revision.Conteo(59, 59, 0, 0)
    assert informe.cota_superior == pytest.approx(1 - 0.05 ** (1 / 59))
    assert informe.cota_ideal == informe.cota_superior
    assert ensayo.candidato.validacion is None
    assert gates.decidir_con(casos[0].medicion.metricas, ensayo.candidato).veredicto is gates.Veredicto.REVIEW


def test_cuenta_errores_de_altura_sin_estimar_la_calidad_visual():
    casos = [_caso(1, error=None), _caso(2, p95=5.1), _caso(3, error=0.09), _caso(4, error=0.05)]
    ensayo = _preparar(casos, tasa_de_revision_maxima=0.25)
    informe = ensayo.evaluar(iter(casos))
    assert informe.reporte.total == revision.Conteo(4, 3, 2, 2)
    assert informe.cota_superior == gates.cota_superior_binomial(2, 3, 0.95)
    assert informe.cota_ideal == gates.cota_superior_binomial(1, 3, 0.95)


def test_sin_aceptaciones_la_cota_es_uno_y_la_tasa_no_esta_definida():
    casos = [_caso(1, p95=3)]
    r = _preparar(casos).evaluar(casos)
    assert r.cota_superior == 1.0
    assert r.reporte.total.tasa_de_falsos_aceptos is None


def test_ninguna_fila_reservada_puede_desaparecer_duplicarse_ni_cambiar_de_imagen():
    a, b, c = _caso(1), _caso(2), _caso(3)
    ensayo = _preparar([a, b])
    cambiado = replace(b, registro=replace(b.registro, sha256_altura_reducida="a" * 64))
    for datos in ([], [a], [a, a], [a, c], [a, c, b], [a, cambiado]):
        with pytest.raises(ValueError):
            ensayo.evaluar(datos)
    with pytest.raises(ValueError):
        _preparar([a, cambiado], entrenamiento=[_caso(3)])
    with pytest.raises(ValueError):
        _preparar([a, _caso(0, prefijo="train")])
    with pytest.raises(ValueError):
        _preparar(
            [a, replace(b, registro=replace(b.registro, sha256_normal_reducida=a.registro.sha256_normal_reducida))]
        )


def test_una_normal_o_altura_repetida_del_entrenamiento_invalida_el_ensayo():
    a, b = _caso(1, prefijo="train"), _caso(2)
    for nombre in ("sha256_normal", "sha256_altura"):
        f = replace(b.registro.fuente, **{nombre: getattr(a.registro.fuente, nombre)})
        with pytest.raises(matsynth.MuestraInvalidaError):
            _preparar([replace(b, registro=replace(b.registro, fuente=f))], [a])


@pytest.mark.parametrize(
    "cambio", [{"caso": "otro"}, {"escenario": "sintetico"}, {"es_control_negativo": True}, {"bordes": Bordes.NEUMANN}]
)
def test_la_identidad_y_el_procedimiento_son_parte_de_cada_observacion(cambio):
    a = _caso(1)
    with pytest.raises(ValueError):
        replace(a, medicion=replace(a.medicion, **cambio))


@pytest.mark.parametrize(
    ("campo", "valor"),
    [
        ("tasa_de_revision_maxima", -0.01),
        ("tasa_de_revision_maxima", float("nan")),
        ("tasa_de_revision_maxima", True),
        ("tasa_de_revision_maxima", 1.1),
        ("confianza", 1.0),
        ("confianza", 0.42),
        ("confianza", False),
    ],
)
def test_las_probabilidades_invalidas_no_dan_un_informe(campo, valor):
    with pytest.raises(ValueError):
        _preparar([_caso(1)], **{campo: valor})


def test_un_ajuste_imposible_se_informa_sin_inventar_un_candidato():
    with pytest.raises(revision.SinMedicionesBuenasError):
        _preparar([_caso(1)], [_caso(2, error=None, prefijo="train")])


def test_el_mejor_caso_coincide_con_enumerar_todos_los_subconjuntos_de_una_prueba_pequena():
    for malas, fraccion in product(range(6), [0.0, 0.2, 0.4, 0.6, 1.0]):
        casos = [_caso(i + 1, error=0.2 if i < malas else 0.0) for i in range(5)]
        cota = _preparar(casos, tasa_de_revision_maxima=fraccion).evaluar(casos).cota_ideal
        posibilidades = []
        for aceptadas in product((False, True), repeat=5):
            n = sum(aceptadas)
            if n and (5 - n) / 5 <= fraccion:
                posibilidades.append(gates.cota_superior_binomial(sum(aceptadas[:malas]), n, 0.95))
        assert cota == min(posibilidades)
