"""NP-D2. Integrar a la resolución original y reducir después."""

from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image

from sky_claw.local.native_parallax.integrate import PONDERACION_DEL_PRODUCTO, Bordes
from sky_claw.local.native_parallax.integrate import integrar as integrar_del_producto
from sky_claw.local.native_parallax.research import np_d2_nativa as nativa


def _normal(n: int, *, empinada: float, rotas: int = 0) -> np.ndarray:
    y, x = np.mgrid[0:n, 0:n] / n
    p = 0.4 * np.cos(2 * np.pi * (x + 2 * y)) + empinada * np.cos(2 * np.pi * (n // 5) * x)
    q = 0.8 * np.cos(2 * np.pi * (x + 2 * y)) + 0.3 * np.sin(6 * np.pi * y)
    v = np.stack((-p, -q, np.ones_like(p)), axis=-1)
    if rotas:
        i = np.random.default_rng(0).integers(0, n, (rotas, 2))
        v[i[:, 0], i[:, 1]] = (0.9, 0.1, -0.2)
    return np.asarray(v / np.linalg.norm(v, axis=-1, keepdims=True))


@pytest.mark.parametrize(("empinada", "rotas"), [(0.0, 0), (3.0, 0), (1.0, 9)])
def test_coincide_con_el_integrador_del_producto(empinada: float, rotas: int) -> None:
    v = _normal(128, empinada=empinada, rotas=rotas)
    esperada = integrar_del_producto(v, bordes=Bordes.PERIODICOS, ponderacion=PONDERACION_DEL_PRODUCTO).altura
    obtenida = nativa.integrar(v)
    assert np.abs(obtenida - esperada).max() <= 2e-3 * np.ptp(esperada)


def test_reducir_la_normal_antes_de_integrar_da_otra_superficie() -> None:
    v = _normal(256, empinada=3.0)
    directa = nativa.reducir(nativa.integrar(v), 64)
    m = v.reshape(64, 4, 64, 4, 3).mean((1, 3))
    despues = nativa.integrar(m / np.linalg.norm(m, axis=-1, keepdims=True))
    y, x = np.mgrid[0:256, 0:256] / 256
    real = nativa.reducir(
        0.4 / (2 * np.pi) * np.sin(2 * np.pi * (x + 2 * y)) - 0.3 / (6 * np.pi) * np.cos(6 * np.pi * y), 64
    )
    # La onda fina (51 ciclos) no entra en 64 píxeles: se compara solo la forma lenta.
    error = [np.sqrt(np.mean((h - h.mean() - real + real.mean()) ** 2)) for h in (directa, despues)]
    assert error[0] < 0.5 * error[1]


def test_sin_convergencia_no_devuelve_una_altura(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nativa, "MAX_ITERACIONES", 1)
    with pytest.raises(nativa.SinConvergenciaError):
        nativa.integrar(_normal(64, empinada=3.0), tolerancia=1e-6)


def test_original_opengl_y_forma() -> None:
    def png(campo: np.ndarray) -> bytes:
        salida = io.BytesIO()
        Image.fromarray(campo).save(salida, format="PNG")
        return salida.getvalue()

    v = _normal(128, empinada=0.0)
    gl = v * (1, -1, 1)
    obtenida = nativa.altura_desde_original(png(np.round((gl * 0.5 + 0.5) * 255).astype(np.uint8)), 64)
    esperada = nativa.reducir(nativa.integrar(v), 64)
    assert np.corrcoef(obtenida.ravel(), esperada.ravel())[0, 1] > 0.999
    with pytest.raises(ValueError, match="cuadrada"):
        nativa.altura_desde_original(png(np.full((64, 128, 3), 128, dtype=np.uint8)), 64)
