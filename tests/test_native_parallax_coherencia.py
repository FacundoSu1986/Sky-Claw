"""El filtro opcional preserva los gradientes exactos y amortigua el error no integrable."""

from __future__ import annotations

import numpy as np
import pytest

from sky_claw.local.native_parallax import integrate as it
from sky_claw.local.native_parallax.espectral import gradientes_espectrales


def _normal(p, q, sx=1.0, sy=1.0):
    v = np.stack(np.broadcast_arrays(-sx * p, -sy * q, 1.0), axis=-1)
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def _integrar(normal, bordes=it.Bordes.PERIODICOS, **kwargs):
    return it.integrar(normal, bordes=bordes, ponderacion=it.PONDERACION_DEL_PRODUCTO, **kwargs)


def _medir(normal, bordes=it.Bordes.PERIODICOS, **kwargs):
    return _integrar(normal, bordes, filtro=it.FiltroDeIntegracion.COHERENCIA, **kwargs)


def _datos(forma, bordes):
    alto, ancho = forma
    x = (np.arange(ancho)[None, :] + 0.5) / ancho
    y = (np.arange(alto)[:, None] + 0.5) / alto
    w = 2 * np.pi if bordes is it.Bordes.PERIODICOS else np.pi
    # Dos escalas limpias, con derivada mixta. La lenta sí es relieve real.
    h = 0.04 * np.cos(w * x) * np.cos(w * y) + 0.003 * np.cos(9 * w * x)
    p = -0.04 * w * np.sin(w * x) * np.cos(w * y) - 0.027 * w * np.sin(9 * w * x)
    q = -0.04 * w * np.cos(w * x) * np.sin(w * y)
    return h, p, q


@pytest.mark.parametrize("bordes", list(it.Bordes))
@pytest.mark.parametrize("forma", [(32, 48), (35, 27), (29, 32), (40, 31)])
@pytest.mark.parametrize(("sx", "sy"), [(1.0, 1.0), (-2.0, 0.7)])
def test_el_relieve_lento_real_y_el_detalle_se_conservan_si_son_integrables(forma, bordes, sx, sy):
    h, p, q = _datos(forma, bordes)
    normal = _normal(p, q, sx, sy)
    antes = normal.copy()
    normal.setflags(write=False)
    res = _medir(normal, bordes, escala_x=sx, escala_y=sy)
    np.testing.assert_array_equal(normal, antes)
    np.testing.assert_allclose(res.altura, h, atol=2e-8, rtol=0)
    assert res.altura.flags.c_contiguous and not res.altura.flags.writeable
    assert abs(res.altura.mean()) < 1e-15
    assert res.iteraciones > 0


def test_reduce_la_deriva_falsa_sin_perder_los_surcos_finos_y_sin_conocer_la_referencia():
    y, x = np.mgrid[:56, :80]
    w = 2 * np.pi
    original = 0.002 * np.cos(11 * w * x / 80) + 0.0013 * np.cos(7 * w * y / 56)
    p, q = gradientes_espectrales(np, original)
    # Igual energía en pendiente integrable espuria y en el componente transversal.
    deriva = 0.003 * w * np.sin(w * x / 80)
    normal = _normal(p + deriva, q + deriva)
    sin = _integrar(normal).altura
    con = _medir(normal).altura
    assert np.linalg.norm(con - original) < 0.6 * np.linalg.norm(sin - original)
    assert np.vdot(original, con) / np.vdot(original, original) == pytest.approx(1.0, abs=0.01)
    # Ningún eje recibe doble peso por almacenar solo media transformada real.
    transpuesta = _medir(normal.transpose(1, 0, 2)[..., [1, 0, 2]]).altura
    np.testing.assert_allclose(transpuesta.T, con, atol=1e-11, rtol=0)
    girada = np.rot90(normal)[..., [1, 0, 2]] * [1.0, -1.0, 1.0]
    np.testing.assert_allclose(_medir(girada).altura, np.rot90(con), atol=1e-11, rtol=0)


def test_una_componente_transversal_de_baja_energia_no_achata_el_relieve_dominante():
    # El objetivo tiene una única frecuencia. El segundo canal aporta ruido transversal
    # con 1/20 de la energía de la pendiente real y no explica ningún cambio en Y.
    _, x = np.mgrid[:31, :37]
    real = 0.01 * np.sin(2.0 * np.pi * x / 37)
    normal = _normal(real, real / np.sqrt(20))
    base = _integrar(normal).altura
    con = _medir(normal).altura
    factor = np.vdot(base, con) / np.vdot(base, base)
    assert 0.95 < factor <= 1.0


def test_la_coherencia_no_crea_pendientes_desde_nz_bajo_el_piso():
    _, p, q = _datos((33, 48), it.Bordes.PERIODICOS)
    normal = _normal(p, q)
    normal[8, 19] = (1.0, 0.0, 0.0)
    a = _medir(normal)
    normal[8, 19] = (0.0, -1.0, 0.0)
    b = _medir(normal)
    assert a.nz_bajo_piso == b.nz_bajo_piso == 1
    np.testing.assert_array_equal(a.altura, b.altura)
    assert np.isfinite(a.altura).all() and a.altura.std() > 0.01


@pytest.mark.parametrize("bordes", list(it.Bordes))
@pytest.mark.parametrize("vector", [(0.0, 0.0, 1.0), (1.0, 0.0, 0.0)])
def test_una_entrada_sin_informacion_no_inventa_relieve(bordes, vector):
    normal = np.broadcast_to(np.array(vector), (16, 16, 3))
    with np.errstate(all="raise"):
        r = _medir(normal, bordes)
    assert not np.any(r.altura)
    assert r.iteraciones == 0
    with pytest.raises(it.AlturaPlanaError):
        it.normalizar_altura(r.altura, it.ModoNormalizacion.MIN_MAX)


def test_por_defecto_no_cambia_ningun_algoritmo_y_cada_combinacion_admitida_tiene_identidad_propia():
    assert {m.value for m in it.FiltroDeIntegracion} == {"ninguno", "coherencia"}
    algoritmos = set()
    for bordes in it.Bordes:
        _, p, q = _datos((26, 34), bordes)
        normal = _normal(p, q)
        sin = _integrar(normal, bordes)
        explicita = _integrar(normal, bordes, filtro=it.FiltroDeIntegracion.NINGUNO)
        np.testing.assert_array_equal(sin.altura, explicita.altura)
        assert sin.algoritmo == explicita.algoritmo
        algoritmos.update(
            (it.integrar(normal, bordes=bordes).algoritmo, sin.algoritmo, _medir(normal, bordes).algoritmo)
        )
        with pytest.raises(it.EntradaInvalidaError, match="ponderaci"):
            it.integrar(normal, bordes=bordes, filtro=it.FiltroDeIntegracion.COHERENCIA)
    assert len(algoritmos) == 6


@pytest.mark.parametrize("invalido", [True, None, "coherencia", 1])
def test_rechaza_una_configuracion_de_filtro_sin_validar(invalido):
    _, p, q = _datos((23, 29), it.Bordes.PERIODICOS)
    with pytest.raises(it.EntradaInvalidaError, match="filtro"):
        _integrar(_normal(p, q), filtro=invalido)
