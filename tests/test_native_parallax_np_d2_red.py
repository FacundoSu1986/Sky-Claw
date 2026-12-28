"""NP-D2. Red periódica del ensayo. Se saltea sin torch, que no es dependencia del proyecto."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from sky_claw.local.native_parallax.integrate import PONDERACION_DEL_PRODUCTO, Bordes, integrar

torch = pytest.importorskip("torch", reason="torch no es dependencia del proyecto")
from sky_claw.local.native_parallax.research import np_d2_red as red  # noqa: E402 - exige torch


def _lote(n: int = 1, lado: int = red.LADO, semilla: int = 0) -> red.Lote:
    g = torch.Generator().manual_seed(semilla)
    normal = torch.randn(n, 3, lado, lado, generator=g) * 0.3
    normal[:, 2] = normal[:, 2].abs() + 1.0
    return red.Lote(
        torch.nn.functional.normalize(normal, dim=1),
        torch.randn(n, lado, lado, generator=g),
        torch.rand(n, 3, lado, lado, generator=g),
        torch.randn(n, 768, 16, 16, generator=g),
        torch.randn(n, 768, generator=g),
        torch.rand(n, lado, lado, generator=g),
    )


def _red() -> red.RedPeriodica:
    torch.manual_seed(1)
    modelo = red.RedPeriodica(8)
    torch.nn.init.normal_(modelo.o.weight, std=0.1)
    return modelo.eval()


@pytest.mark.parametrize(("espejo", "giros"), red.SIMETRIAS)
def test_girar_la_normal_conmuta_con_integrar(espejo: bool, giros: int) -> None:
    y, x = np.mgrid[0:64, 0:64] * 2 * np.pi / 64
    p, q = 0.3 * np.cos(x + 2 * y), 0.2 * np.sin(3 * x - y)
    normal = np.dstack([-p, -q, np.ones_like(p)])
    normal /= np.linalg.norm(normal, axis=2, keepdims=True)

    def altura(n: np.ndarray) -> np.ndarray:
        return integrar(n, bordes=Bordes.PERIODICOS, ponderacion=PONDERACION_DEL_PRODUCTO).altura

    base = _lote(lado=64)
    lote = red.Lote(
        torch.from_numpy(normal).permute(2, 0, 1)[None],
        torch.from_numpy(altura(normal).copy())[None],
        base.color,
        base.mapa,
        base.resumen,
    )
    girado = red.transformar(lote, espejo, giros, (3, 5))
    nueva = altura(np.ascontiguousarray(girado.normal[0].permute(1, 2, 0).numpy()))
    np.testing.assert_allclose(nueva, girado.wls[0].numpy(), atol=1e-7 * np.ptp(nueva) + 1e-9)


@pytest.mark.parametrize(("espejo", "giros"), red.SIMETRIAS)
def test_deshacer_devuelve_la_altura_a_su_lugar(espejo: bool, giros: int) -> None:
    lote = _lote()
    assert torch.equal(red.deshacer(red.transformar(lote, espejo, giros).wls, espejo, giros), lote.wls)


def test_la_red_es_periodica() -> None:
    modelo, lote = _red(), _lote()
    # 32 píxeles es un paso entero en el nivel más profundo; en los rasgos de 16×16 equivale a 4 celdas.
    corrido = red.transformar(lote, False, 0, (4, 8))
    with torch.no_grad():
        a, qa = modelo(*red.entradas(lote), lote.mapa, lote.resumen)
        b, qb = modelo(*red.entradas(corrido), corrido.mapa, corrido.resumen)
    torch.testing.assert_close(a.roll((32, 64), (1, 2)), b, atol=2e-4, rtol=0)
    torch.testing.assert_close(qa, qb, atol=2e-4, rtol=0)


def test_una_normal_plana_no_produce_valores_no_finitos() -> None:
    lote = _lote()
    lote.normal[:] = torch.tensor([0.0, 0.0, 1.0])[None, :, None, None]
    lote.wls[:] = 0
    lote.color[:] = 0.5
    x, _ = red.entradas(lote)
    assert torch.isfinite(x).all()
    prediccion = red.predecir([_red()], lote)
    assert np.isfinite(prediccion.altura).all() and np.isfinite(list(prediccion.rasgos.values())).all()


def test_fundir_conserva_una_altura_que_la_red_no_cambia() -> None:
    y, x = np.mgrid[0:512, 0:512] * 2 * np.pi / 512
    altura = np.sin(3 * x + y) + 0.3 * np.cos(7 * y - 5 * x) + 0.05 * np.sin(128 * x + 0.4)
    reducida = altura.reshape(128, 4, 128, 4).mean((1, 3))
    fundida = red.fundir(4.0 * reducida + 7.0, altura)
    normalizar = lambda h: (h - h.min()) / np.ptp(h)  # noqa: E731 - local a la prueba
    assert np.sqrt(np.mean((normalizar(fundida) - normalizar(altura)) ** 2)) < 1e-6


def test_entrenar_es_reproducible_y_no_toca_los_datos() -> None:
    datos = _lote(6)
    assert datos.altura is not None
    copia = datos.altura.clone()
    receta = red.Receta(epocas=1, ancho=8, tamano_de_lote=2, semilla=3)
    a, b = (red.entrenar(datos, receta, avisar=lambda _: None) for _ in range(2))
    assert a["receta"] == b["receta"]
    assert all(torch.equal(a["pesos"][k], b["pesos"][k]) for k in a["pesos"])
    assert torch.equal(datos.altura, copia)


def test_dino_exige_la_huella_fijada(tmp_path: Path) -> None:
    ruta = tmp_path / "model.safetensors"
    ruta.write_bytes(b"\x02\x00\x00\x00\x00\x00\x00\x00{}")
    with pytest.raises(ValueError, match="huella"):
        red.DinoV2Small(ruta)
