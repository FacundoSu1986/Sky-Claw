"""Normales fuera del dominio de una altura (``nz <= 0`` o casi): no pueden decidir la altura de TODA la textura.

Hallazgo del rig (2026-10-24, ``wrcitywall01_n.dds`` de Skyland AIO, BC7 2048²): 7 píxeles de 4,2 millones traen
``nz < 0`` (BC7 cuantiza un borde muy inclinado por debajo del horizonte). La inversa ``p = -nx / nz`` con el piso
numérico ``1e-6`` les da un gradiente ~1e6, y Frankot–Chellappa reparte ese gradiente como un dipolo sobre toda la
textura: la altura integrada era una mancha de baja frecuencia sin rastro de las piedras (acuerdo p95 44.8°,
correlación con el difuso −0.015) y con min-max quedaba casi plana (los extremos del dipolo se comían el rango).

La propiedad, enunciada sobre el mecanismo: **un píxel cuyo gradiente no está acotado tiene que pesar lo que vale su
``nz``, no lo que vale su inversa**. La integración del producto (``PONDERACION_DEL_PRODUCTO``) pondera por ``nz``, así
que el aporte de cada píxel queda acotado por su ``nx``, y fuera del dominio (``nz`` bajo el piso) pide pendiente nula
con el peso medio (relleno suave; ver ``integrate.py``).

Cómo se ancla, enumerando y no muestreando:

- cada formato de entrada que el decodificador ACEPTA (la familia se congela contra las listas cerradas de
  ``decode.py``: un formato nuevo rompe el test hasta que se le escribe su receta) × cada normalización, por el camino
  de producción (``lote._medir``), con un bloque fuera del dominio;
- cada clase de píxel fuera del dominio (negativo, cero, bajo el piso, diminuto sobre el piso) en el integrador;
- cada llamador de producto de ``integrar`` pasa la ponderación del producto (por AST: un llamador nuevo rompe el ancla).
"""

from __future__ import annotations

import ast
import dataclasses
import pathlib
import struct
from collections.abc import Callable

import pytest

np = pytest.importorskip("numpy")
imagen = pytest.importorskip("PIL.Image")

from sky_claw.local.native_parallax import decode, integrate  # noqa: E402
from sky_claw.local.native_parallax.espectral import gradientes_espectrales  # noqa: E402
from sky_claw.local.native_parallax.gates import decidir  # noqa: E402
from sky_claw.local.native_parallax.integrate import (  # noqa: E402
    ALGORITMO_PONDERADO_NEUMANN,
    ALGORITMO_PONDERADO_PERIODICO,
    Bordes,
    EntradaInvalidaError,
    ModoNormalizacion,
    Ponderacion,
    SinConvergenciaError,
    integrar,
)
from sky_claw.local.native_parallax.lote import ParametrosDelLote, _medir  # noqa: E402
from sky_claw.local.native_parallax.metrics import acuerdo_normal  # noqa: E402
from tests.test_native_parallax_decode import _bloque_bc5, _bloque_bc7_modo6, _dds, _dds_clasico  # noqa: E402
from tests.test_native_parallax_integrate import _normal_del_coseno  # noqa: E402

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
_PAQUETE = _RAIZ / "sky_claw" / "local" / "native_parallax"

_LADO = 64
_BLOQUE = 4


# ---------------------------------------------------------------------------
# La verdad: una altura suave periódica y su normal por bloques de 4x4
# ---------------------------------------------------------------------------


def _altura_verdadera(lado: int = _LADO) -> np.ndarray:
    y, x = np.mgrid[0:lado, 0:lado] / lado
    return 0.08 * np.sin(2 * np.pi * x) * np.sin(2 * np.pi * y) + 0.03 * np.cos(2 * np.pi * 2 * x)


def _normal_de_altura(altura: np.ndarray, sx: float = 1.0, sy: float = 1.0) -> np.ndarray:
    """Normal ``normalize(-sx·p, -sy·q, 1)`` con la derivada espectral del producto: integrable exacta con esas escalas."""
    p, q = gradientes_espectrales(np, altura)
    vector = np.stack((-sx * p, -sy * q, np.ones_like(p)), axis=-1)
    return vector / np.linalg.norm(vector, axis=-1, keepdims=True)


def _rgb_por_bloque() -> np.ndarray:
    """(16, 16, 3) uint8: la normal del centro de cada bloque; el bloque (5, 9) queda fuera del dominio (B < 128)."""
    normal = _normal_de_altura(_altura_verdadera())
    centros = normal[_BLOQUE // 2 :: _BLOQUE, _BLOQUE // 2 :: _BLOQUE]
    rgb = np.round((centros * 0.5 + 0.5) * 255).astype(np.uint8)
    rgb[5, 9] = (230, 128, 100)  # nz = 100/255·2 − 1 < 0: borde cuantizado por debajo del horizonte
    return rgb


def _por_pixel(por_bloque: np.ndarray) -> np.ndarray:
    return np.repeat(np.repeat(por_bloque, _BLOQUE, axis=0), _BLOQUE, axis=1)


def _bloques(por_bloque: np.ndarray, codificar: Callable[[tuple[int, ...]], bytes]) -> bytes:
    return b"".join(codificar(tuple(int(c) for c in por_bloque[f, c])) for f in range(16) for c in range(16))


# ---------------------------------------------------------------------------
# Una receta por formato ACEPTADO (la familia se congela contra decode.py)
# ---------------------------------------------------------------------------


def _png_rgb(ruta: pathlib.Path) -> None:
    imagen.fromarray(_por_pixel(_rgb_por_bloque()), mode="RGB").save(ruta, format="PNG")


def _png_rgba(ruta: pathlib.Path) -> None:
    rgb = _por_pixel(_rgb_por_bloque())
    alfa = np.full(rgb.shape[:2] + (1,), 40, dtype=np.uint8)  # el alfa de un _n de Skyrim es otra señal
    imagen.fromarray(np.concatenate((rgb, alfa), axis=-1), mode="RGBA").save(ruta, format="PNG")


def _dds_clasico_rgba(ruta: pathlib.Path) -> None:
    """Códec ``dds_rgb``: cabecera clásica con las máscaras en orden RGBA, que Pillow lee por el camino general."""
    rgb = _por_pixel(_rgb_por_bloque())
    rgba = np.concatenate((rgb, np.full(rgb.shape[:2] + (1,), 40, dtype=np.uint8)), axis=-1)
    ruta.write_bytes(_dds_clasico(0x41, 32, 0xFF, 0xFF00, 0xFF0000, 0xFF000000, rgba.tobytes(), lado=_LADO))


def _dds_clasico_bgra(ruta: pathlib.Path) -> None:
    """A8R8G8B8, el DDS sin comprimir que escribe Pillow: códec ``raw`` desde 13.1.0, ``dds_rgb`` hasta 13.0.0."""
    rgb = _por_pixel(_rgb_por_bloque())
    alfa = np.full(rgb.shape[:2] + (1,), 40, dtype=np.uint8)
    imagen.fromarray(np.concatenate((rgb, alfa), axis=-1), mode="RGBA").save(ruta, format="DDS")


def _dds_dx10_rgba(ruta: pathlib.Path) -> None:
    """Códec ``raw``: DXGI_FORMAT_R8G8B8A8_UNORM (28) con cabecera DX10."""
    rgb = _por_pixel(_rgb_por_bloque())
    rgba = np.concatenate((rgb, np.full(rgb.shape[:2] + (1,), 40, dtype=np.uint8)), axis=-1)
    ruta.write_bytes(_dds(_LADO, _LADO, rgba.tobytes(), fourcc=b"DX10", dxgi=28))


def _bloque_bc1(rgb: tuple[int, ...]) -> bytes:
    r, g, b = rgb
    color = ((r * 31 + 127) // 255) << 11 | ((g * 63 + 127) // 255) << 5 | ((b * 31 + 127) // 255)
    return struct.pack("<HHI", color, color, 0)


def _dds_dxt1(ruta: pathlib.Path) -> None:
    ruta.write_bytes(_dds(_LADO, _LADO, _bloques(_rgb_por_bloque(), _bloque_bc1), fourcc=b"DXT1"))


def _dds_bc1(ruta: pathlib.Path) -> None:
    """El mismo formato que DXT1 con cabecera DX10 (DXGI_FORMAT_BC1_UNORM = 71): Pillow lo rotula ``BC1``."""
    ruta.write_bytes(_dds(_LADO, _LADO, _bloques(_rgb_por_bloque(), _bloque_bc1), fourcc=b"DX10", dxgi=71))


def _dds_bc5(ruta: pathlib.Path) -> None:
    por_bloque = _rgb_por_bloque()
    por_bloque[5, 9] = (255, 255, 0)  # BC5 no tiene B: fuera del disco unidad, Z se fija en 0 (``clamped_pixels``)
    ruta.write_bytes(_dds(_LADO, _LADO, _bloques(por_bloque, lambda c: _bloque_bc5(c[0], c[1])), fourcc=b"ATI2"))


def _dds_bc7(ruta: pathlib.Path) -> None:
    # Modo 6 sólido: cada canal sale ``(c << 1) | 1``; el alfa lleva otra señal, como el _n real (0–105).
    payload = _bloques(_rgb_por_bloque(), lambda c: _bloque_bc7_modo6(c[0] >> 1, c[1] >> 1, c[2] >> 1, a=20))
    ruta.write_bytes(_dds(_LADO, _LADO, payload, fourcc=b"DX10", dxgi=98))


# Formatos de bloques: uno por cada elemento de ``decode._FORMATOS_DDS_DE_BLOQUES_VERIFICADOS``.
_RECETAS_DE_BLOQUES: dict[str, Callable[[pathlib.Path], None]] = {
    "DXT1": _dds_dxt1,
    "BC1": _dds_bc1,
    "BC5": _dds_bc5,
    "BC7": _dds_bc7,
}
# DDS sin comprimir: uno por cada códec de ``decode._CODECS_DDS_SIN_COMPRIMIR``.
_RECETAS_SIN_COMPRIMIR: dict[str, Callable[[pathlib.Path], None]] = {
    "dds_rgb": _dds_clasico_rgba,
    "raw": _dds_dx10_rgba,
}
# PNG: uno por cada modo de ``decode._MODOS_ADMITIDOS``.
_RECETAS_PNG: dict[str, Callable[[pathlib.Path], None]] = {"RGB": _png_rgb, "RGBA": _png_rgba}

_RECETAS: dict[str, Callable[[pathlib.Path], None]] = {
    **{f"DDS_{k}": v for k, v in _RECETAS_DE_BLOQUES.items()},
    **{f"DDS_{k}": v for k, v in _RECETAS_SIN_COMPRIMIR.items()},
    "DDS_clasico_bgra": _dds_clasico_bgra,
    **{f"PNG_{k}": v for k, v in _RECETAS_PNG.items()},
}


@pytest.mark.parametrize("modo", list(ModoNormalizacion))
@pytest.mark.parametrize("formato", [*sorted(_RECETAS), "DXT5", "BC3"])
def test_neutra_uniforme_no_se_convierte_en_una_rampa_con_neumann(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, formato: str, modo: ModoNormalizacion
) -> None:
    """Un cero cuantizado se lee como una pendiente pequeña. Estirarla a [0,1] inventaba un relieve entero."""
    import sys

    from sky_claw.local.native_parallax import lote

    assert {"DXT5", "BC3"} == decode._FORMATOS_DXT5
    ruta = tmp_path / "sin_relieve.dds"
    # El modo 6 de esta fixture BC7 produce los valores impares 127 y 255.
    plano = np.full((16, 16, 3), (127, 127, 255), dtype=np.uint8)
    monkeypatch.setattr(sys.modules[__name__], "_rgb_por_bloque", lambda: plano.copy())
    canales = [decode.CanalesDXT5.RECHAZAR]
    if formato in decode._FORMATOS_DXT5:
        bloque = struct.pack("<B7x", 128) + _bloque_bc1((128, 128, 255))
        dx10 = formato == "BC3"
        ruta.write_bytes(_dds(4, 4, bloque, fourcc=b"DX10" if dx10 else b"DXT5", dxgi=77 if dx10 else None))
        canales = [decode.CanalesDXT5.RGB, decode.CanalesDXT5.AG]
    elif formato == "DDS_BC5":
        ruta.write_bytes(_dds(4, 4, _bloque_bc5(128, 127), fourcc=b"ATI2"))
    else:
        _RECETAS[formato](ruta)
    for distribucion in canales:
        parametros = dataclasses.replace(_parametros(modo, Bordes.NEUMANN), dxt5=distribucion)
        medida = _medir(ruta, parametros, decidir)
        assert isinstance(medida, lote._NormalNeutra)
        assert medida.huella_de_la_normal == lote._huella_acotada(ruta)


@pytest.mark.parametrize("forma", [(7, 7), (31, 64), (33, 37), (30, 38)])
@pytest.mark.parametrize("ponderacion", list(Ponderacion))
def test_una_pendiente_constante_en_el_toro_no_introduce_relieve_por_redondeo(
    forma: tuple[int, int], ponderacion: Ponderacion
) -> None:
    v = np.array([0.3, -0.4, 1.0])
    normal = np.broadcast_to(v / np.linalg.norm(v), (*forma, 3))
    periodica = integrar(normal, bordes=Bordes.PERIODICOS, ponderacion=ponderacion)
    assert not periodica.altura.any()
    assert not periodica.altura.flags.writeable
    assert periodica.iteraciones == 0
    # Con bordes libres una pendiente constante intencional sí describe un plano inclinado.
    libre = integrar(normal, bordes=Bordes.NEUMANN, ponderacion=ponderacion)
    assert np.ptp(libre.altura) > 0.2


@pytest.mark.parametrize("canal", [0, 1, 2])
def test_una_variacion_de_un_codigo_no_se_borra_como_si_fuera_una_normal_uniforme(
    tmp_path: pathlib.Path, canal: int
) -> None:
    ruta = tmp_path / "detalle.png"
    pixeles = np.full((9, 7, 3), (128, 127, 255), dtype=np.uint8)
    pixeles[3, 4, canal] -= 1
    imagen.fromarray(pixeles).save(ruta)
    assert not decode.NormalDecoder().decode(ruta).neutra_uniforme


def test_en_bc7_el_bit_compartido_puede_representar_el_azul_maximo_como_254(tmp_path: pathlib.Path) -> None:
    ruta = tmp_path / "bc7.dds"
    ruta.write_bytes(_dds(4, 4, _bloque_bc7_modo6(64, 64, 127, p=0), fourcc=b"DX10", dxgi=98))
    assert decode.NormalDecoder().decode(ruta).neutra_uniforme


def test_dxt5nm_solo_usa_alfa_y_verde_para_distinguir_una_normal_neutra(tmp_path: pathlib.Path) -> None:
    ruta = tmp_path / "dos_bloques.dds"
    bloque = _bloque_bc1((255, 127, 0))
    alfa = struct.pack("<B7x", 128)
    ruta.write_bytes(_dds(8, 4, alfa + bloque + alfa + _bloque_bc1((0, 127, 255)), fourcc=b"DXT5"))
    ag = decode.NormalDecoder(dxt5=decode.CanalesDXT5.AG)
    assert ag.decode(ruta).neutra_uniforme
    assert not decode.NormalDecoder(dxt5=decode.CanalesDXT5.RGB).decode(ruta).neutra_uniforme
    ruta.write_bytes(_dds(8, 4, alfa + bloque + struct.pack("<B7x", 127) + bloque, fourcc=b"DXT5"))
    assert not ag.decode(ruta).neutra_uniforme


@pytest.mark.parametrize("forma", [(13, 28), (31, 37), (60, 92)])
@pytest.mark.parametrize("transponer", [False, True])
def test_las_franjas_transversales_no_filtran_redondeo_a_la_altura_periodica(
    tmp_path: pathlib.Path, forma: tuple[int, int], transponer: bool
) -> None:
    # Cada fila solo aporta una constante o una alternancia de período dos (Nyquist).
    y, x = np.mgrid[: forma[0], : forma[1]]
    franjas = y % 3 == 1
    if forma[1] % 2 == 0:
        franjas ^= x % 2 == 1
    rgba = np.full((*forma, 4), (0, 128, 255, 255), dtype=np.uint8)
    rgba[..., 0] = np.where(franjas, 255, 0)
    if transponer:
        rgba = rgba.transpose(1, 0, 2)[..., [1, 0, 2, 3]]
    ruta = tmp_path / "franjas.dds"
    imagen.fromarray(rgba).save(ruta, format="DDS")
    with pytest.raises(integrate.AlturaPlanaError, match="rango"):
        _medir(ruta, ParametrosDelLote(), decidir)
    campo = decode.NormalDecoder().decode(ruta).normal
    for ponderacion in Ponderacion:
        r = integrar(campo, bordes=Bordes.PERIODICOS, ponderacion=ponderacion)
        assert r.iteraciones == 0 and not r.altura.any()


def test_el_aporte_ponderado_nulo_respeta_los_huecos_y_el_detalle_pequeno() -> None:
    y, x = np.mgrid[:31, :37]
    nx = 0.33 * np.sin(4.0 * np.pi * y / 31)
    ny = 0.51 * np.cos(2.0 * np.pi * x / 37)
    normal = np.stack((nx, ny, np.sqrt(1.0 - nx**2 - ny**2)), axis=-1)

    def medir(n: np.ndarray) -> np.ndarray:
        return integrar(n, bordes=Bordes.PERIODICOS, ponderacion=Ponderacion.NZ).altura

    # En la ponderada la contribución es proporcional a nx y ny, incluso si nz varía.
    assert not medir(normal).any()
    con_detalle = normal.copy()
    con_detalle[..., 0] += 1e-10 * np.sin(2.0 * np.pi * x / 37)
    con_detalle[..., 2] = np.sqrt(1.0 - con_detalle[..., 0] ** 2 - ny**2)
    assert np.ptp(medir(con_detalle)) > 1e-12
    # La misma dirección en XY deja de cancelarse si se quita la contribución de un píxel.
    normal[4, 5, 2] *= -1.0
    assert np.ptp(medir(normal)) > 1e-5


def test_hay_una_receta_por_cada_formato_que_el_decodificador_acepta() -> None:
    # Si decode.py acepta un formato nuevo, este test rompe hasta que se le escribe su receta (y entra abajo).
    assert set(_RECETAS_DE_BLOQUES) == decode._FORMATOS_DDS_DE_BLOQUES_VERIFICADOS
    assert set(_RECETAS_SIN_COMPRIMIR) == decode._CODECS_DDS_SIN_COMPRIMIR
    assert set(_RECETAS_PNG) == set(decode._MODOS_ADMITIDOS)
    assert decode._CONTENEDORES_ADMITIDOS == ("PNG", "DDS")


@pytest.mark.parametrize("codec", sorted(_RECETAS_SIN_COMPRIMIR))
def test_cada_receta_sin_comprimir_usa_de_verdad_el_codec_que_nombra(tmp_path: pathlib.Path, codec: str) -> None:
    # Pillow 13.1.0 cambió de códec una receta sin avisar: el nombre seguía diciendo ``dds_rgb`` y nadie lo recorría.
    ruta = tmp_path / "n.dds"
    _RECETAS_SIN_COMPRIMIR[codec](ruta)
    with imagen.open(ruta) as abierta:
        assert {nombre for nombre, _ in decode._tiles(abierta)} == {codec}


def _parametros(modo: ModoNormalizacion, bordes: Bordes = Bordes.PERIODICOS) -> ParametrosDelLote:
    if modo is ModoNormalizacion.PERCENTILES:
        return ParametrosDelLote(bordes=bordes, normalizacion=modo, percentil_bajo=2.0, percentil_alto=98.0)
    return ParametrosDelLote(bordes=bordes, normalizacion=modo)


_ALGORITMO_DEL_PRODUCTO = {
    Bordes.PERIODICOS: ALGORITMO_PONDERADO_PERIODICO,
    Bordes.NEUMANN: ALGORITMO_PONDERADO_NEUMANN,
}


def _correlacion(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.corrcoef(np.asarray(a, dtype=np.float64).ravel(), b.ravel())[0, 1])


@pytest.mark.parametrize("bordes", list(Bordes), ids=lambda b: b.value)
@pytest.mark.parametrize("modo", list(ModoNormalizacion), ids=lambda m: m.value)
@pytest.mark.parametrize("formato", sorted(_RECETAS))
def test_un_bloque_fuera_del_dominio_no_borra_la_altura_en_ningun_formato_aceptado(
    tmp_path: pathlib.Path, formato: str, modo: ModoNormalizacion, bordes: Bordes
) -> None:
    ruta = tmp_path / "muro_n.dds"
    _RECETAS[formato](ruta)
    decodificada = decode.NormalDecoder().decode(ruta)
    # La receta de verdad deja un bloque fuera del dominio (si no, el test no prueba nada).
    assert float(decodificada.normal[..., 2].min()) <= 0.0

    medida = _medir(ruta, _parametros(modo, bordes), decidir)

    # Medido antes del arreglo (bordes periódicos): correlación 0.18–0.41 (el dipolo del bloque se comía la textura) y
    # p95 ~35°. Con la integración ponderada la escalera de bloques de 4x4 es lo que queda.
    assert _correlacion(medida.altura, _altura_verdadera()) > 0.95
    assert medida.metricas.acuerdo_p95_grados < 15.0
    assert medida.algoritmo == _ALGORITMO_DEL_PRODUCTO[bordes]
    # Con min-max los extremos del dipolo dejaban todo en un hilo alrededor de 0.5 (el _p "plano" del rig).
    assert float(np.percentile(medida.altura, 98) - np.percentile(medida.altura, 2)) > 0.5


# ---------------------------------------------------------------------------
# Pendientes y fondos cuantizados con bordes de Neumann
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("convencion", list(decode.ConvencionNormal))
@pytest.mark.parametrize("codigo", [127, 128])
@pytest.mark.parametrize("filtro", list(integrate.FiltroDeIntegracion))
def test_neumann_quita_la_rampa_de_las_mesetas_sin_aplanar_los_ladrillos(
    tmp_path: pathlib.Path, convencion: decode.ConvencionNormal, codigo: int, filtro: integrate.FiltroDeIntegracion
) -> None:
    # Tres píxeles de relieve en una textura de 1024. La grilla chica mantiene la escala de textura.
    y, x = (np.indices((144, 144)) + 0.5) / 144

    def junta(t: np.ndarray, ancho: float) -> tuple[np.ndarray, np.ndarray]:
        s = (5 * t + 0.5) % 1 - 0.5
        a = np.pi * np.clip(s / ancho, -1, 1)
        return (1 + np.cos(a)) / 2, np.where(np.abs(s) < ancho, -2.5 * np.pi / ancho * np.sin(a), 0)

    a, da = junta(x, 0.085)
    b, db = junta(y, 0.09)
    amp = 3 / 1024
    verdad = -amp * (a + b - a * b)
    signo = 1 if convencion is decode.ConvencionNormal.DIRECTX else -1
    v = np.stack((amp * da * (1 - b), signo * amp * db * (1 - a), np.ones_like(x)), axis=-1)
    v /= np.linalg.norm(v, axis=2, keepdims=True)
    rgb = np.rint((v + 1.0) * 127.5).astype(np.uint8)
    rgb[v == 0.0] = codigo
    ruta = tmp_path / "ladrillos.png"
    imagen.fromarray(rgb).save(ruta)
    parametros = ParametrosDelLote(bordes=Bordes.NEUMANN, convencion=convencion, filtro=filtro)
    medida = _medir(ruta, parametros, decidir)
    assert _correlacion(medida.altura, verdad) > 0.98


@pytest.mark.parametrize("formato", [*sorted(_RECETAS), "DXT5", "BC3"])
def test_neumann_corrige_el_codigo_dominante_en_los_canales_de_cada_formato(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, formato: str
) -> None:
    import sys

    ruta = tmp_path / "meseta.dds"
    rgb = np.full((16, 16, 3), (127, 127, 255), dtype=np.uint8)
    rgb[0, 0] = (181, 157, 241)
    monkeypatch.setattr(sys.modules[__name__], "_rgb_por_bloque", lambda: rgb.copy())
    canales = [decode.CanalesDXT5.RECHAZAR]
    if formato in decode._FORMATOS_DXT5:
        dx10 = formato == "BC3"

        def bloque(c: tuple[int, ...]) -> bytes:
            return struct.pack("<B7x", c[0]) + _bloque_bc1(c)

        ruta.write_bytes(
            _dds(64, 64, _bloques(rgb, bloque), fourcc=b"DX10" if dx10 else b"DXT5", dxgi=77 if dx10 else None)
        )
        canales = [decode.CanalesDXT5.RGB, decode.CanalesDXT5.AG]
    else:
        _RECETAS[formato](ruta)
    for distribucion in canales:
        bruto = decode.NormalDecoder(dxt5=distribucion).decode(ruta)
        ajustado = decode.NormalDecoder(dxt5=distribucion, centrar_neutro=True).decode(ruta)
        assert not ajustado.neutra_uniforme
        assert (bruto.normal[-1, -1, :2] != 0.0).all()
        np.testing.assert_array_equal(ajustado.normal[-1, -1], [0.0, 0.0, 1.0])
        np.testing.assert_array_equal(ajustado.normal[0, 0], bruto.normal[0, 0])
        np.testing.assert_allclose(np.linalg.norm(ajustado.normal, axis=2), 1.0, atol=1e-14)
        np.testing.assert_array_equal(ajustado.confidence, np.clip(ajustado.normal[..., 2], 0.0, 1.0))


@pytest.mark.parametrize("eje", [0, 1])
@pytest.mark.parametrize("desvio", [-0.025, 0.025])
def test_una_mayoria_pequena_no_introduce_una_rampa_en_una_onda_tenue(
    tmp_path: pathlib.Path, eje: int, desvio: float
) -> None:
    # El segundo armónico hace que el reparto de los códigos 127 y 128 sea 66 a 62, no 64 a 64.
    y, x = (np.indices((128, 128)) + 0.5) * (6 * np.pi / 128)
    h = 0.00024 * (np.cos(x) + np.cos(y) + desvio * np.sin(2 * x))
    p = 0.00024 * 6 * np.pi * (-np.sin(x) + 2 * desvio * np.cos(2 * x))
    q = -0.00024 * 6 * np.pi * np.sin(y)
    if eje == 1:
        h, p, q = h.T, q.T, p.T
    v = np.stack((-p, -q, np.ones_like(p)), axis=-1)
    v /= np.linalg.norm(v, axis=-1, keepdims=True)
    rgb = np.rint((v + 1) * 127.5).astype(np.uint8)
    assert sorted(np.unique(rgb[..., eje], return_counts=True)[1]) == [62 * 128, 66 * 128]
    ruta = tmp_path / "onda.png"
    imagen.fromarray(rgb).save(ruta)
    medida = _medir(ruta, ParametrosDelLote(bordes=Bordes.NEUMANN), decidir)
    assert _correlacion(medida.altura, h) > 0.95


def test_el_empate_de_codigos_conserva_la_onda_tenue_y_una_inclinacion_real_no_se_recentra(
    tmp_path: pathlib.Path,
) -> None:
    ruta = tmp_path / "pared.png"
    v = np.full((32, 32, 3), (127, 128, 255), dtype=np.uint8)
    v[:, 16:, 0] = 128
    imagen.fromarray(v).save(ruta)
    ajustado = decode.NormalDecoder(centrar_neutro=True)
    n = ajustado.decode(ruta).normal
    assert (n[:, :16, 0] < 0).all() and (n[:, 16:, 0] > 0).all()
    assert not n[..., 1].any()
    # El centro no se infiere de la media. Una pared inclinada de verdad conserva su dirección.
    for valor in ((163, 149, 247), (128, 163, 250)):
        v[:] = valor
        imagen.fromarray(v).save(ruta)
        np.testing.assert_array_equal(ajustado.decode(ruta).normal, decode.NormalDecoder().decode(ruta).normal)


@pytest.mark.parametrize("bordes", list(Bordes))
def test_solo_neumann_versiona_el_tratamiento_del_neutro_y_lo_aplica_al_lote(
    tmp_path: pathlib.Path, bordes: Bordes
) -> None:
    ruta = tmp_path / "fondo.png"
    pixeles = np.full((32, 32, 3), (128, 128, 255), dtype=np.uint8)
    pixeles[:, 3:6, 0] = 138
    pixeles[:, 26:29, 0] = 117
    imagen.fromarray(pixeles).save(ruta)
    parametros = ParametrosDelLote(bordes=bordes)
    modo = bordes is Bordes.NEUMANN
    assert parametros.a_parametros_de_procedencia().get("neutro") == ("balance-por-eje-v1" if modo else None)
    n = decode.NormalDecoder(centrar_neutro=modo).decode(ruta).normal
    z = integrar(n, bordes=bordes, ponderacion=integrate.PONDERACION_DEL_PRODUCTO).altura
    np.testing.assert_allclose(_medir(ruta, parametros, decidir).altura, (z - z.min()) / np.ptp(z), atol=1e-12)


@pytest.mark.parametrize("centro", [(123, 125), (132, 130), (123, 130), (132, 125)])
@pytest.mark.parametrize("formato", ["BC1", "DXT1", "BC3", "DXT5"])
def test_en_rgb565_el_detalle_tambien_inclinado_distingue_una_pendiente_real_del_neutro(
    tmp_path: pathlib.Path, centro: tuple[int, int], formato: str
) -> None:
    # Los códigos 123/132 y 125/130 sirven tanto para el cero como para una pendiente apreciable.
    # En este caso las juntas son simétricas alrededor de la misma inclinación que la pared.
    rgb = np.full((16, 16, 3), (*centro, 255), dtype=np.uint8)
    rgb[0, :, :2] -= np.array([32, 16], dtype=np.uint8)
    rgb[-1, :, :2] += np.array([32, 16], dtype=np.uint8)
    bc3 = formato in decode._FORMATOS_DXT5
    dx10 = formato in {"BC1", "BC3"}
    cuatrocc = b"DX10" if dx10 else formato.encode("ascii")
    canales = decode.CanalesDXT5.RGB if bc3 else decode.CanalesDXT5.RECHAZAR
    ruta = tmp_path / "pendiente.dds"
    alfa = struct.pack("<B7x", 255) if bc3 else b""
    bloques = _bloques(rgb, lambda c: alfa + _bloque_bc1(c))
    ruta.write_bytes(_dds(64, 64, bloques, fourcc=cuatrocc, dxgi=(77 if bc3 else 71) if dx10 else None))
    bruto = decode.NormalDecoder(dxt5=canales).decode(ruta)
    corregido = decode.NormalDecoder(dxt5=canales, centrar_neutro=True).decode(ruta)
    assert not bruto.neutra_uniforme
    np.testing.assert_array_equal(corregido.normal, bruto.normal)


# ---------------------------------------------------------------------------
# El integrador ponderado
# ---------------------------------------------------------------------------


def _normal_con_un_pixel(nz: float) -> np.ndarray:
    normal = _normal_de_altura(_altura_verdadera()).copy()
    normal[20, 40] = (0.6, 0.0, nz)
    normal[20, 40] /= np.linalg.norm(normal[20, 40])
    return normal


@pytest.mark.parametrize(
    "nz",
    [-0.2, 0.0, 1e-9, 1e-5],
    ids=["negativo", "cero", "bajo-el-piso", "diminuto-sobre-el-piso"],
)
@pytest.mark.parametrize("bordes", list(Bordes), ids=lambda b: b.value)
def test_un_solo_pixel_fuera_del_dominio_no_decide_la_altura(nz: float, bordes: Bordes) -> None:
    normal = _normal_con_un_pixel(nz)
    verdad = _altura_verdadera()

    uniforme = integrar(normal, bordes=bordes)
    ponderada = integrar(normal, bordes=bordes, ponderacion=Ponderacion.NZ)

    # El defecto, reproducido: con la inversa sin acotar, UN píxel decide la altura de la textura entera.
    assert _correlacion(uniforme.altura, verdad) < 0.5
    assert _correlacion(ponderada.altura, verdad) > 0.99
    assert acuerdo_normal(normal, ponderada.altura, bordes=bordes).p95_grados < 2.0


@pytest.mark.parametrize("lado", [8, 24])
@pytest.mark.parametrize("bordes", list(Bordes), ids=lambda b: b.value)
def test_un_hueco_grande_fuera_del_dominio_converge_gracias_al_relleno(lado: int, bordes: Bordes) -> None:
    # Región indefinida (un bloque de normales bajo el horizonte, como el exterior del disco de un BC5): sin el relleno
    # (peso CERO ahí) el sistema queda casi singular. Medido en 64x64 con periódicos: un hueco de 8x8 tardaba 296
    # iteraciones y uno de 24x24 no convergía en el tope; con el relleno (pendiente nula con el peso medio) tardan 8.
    # Los tests de un píxel o de un bloque de 4x4 no lo notan: ahí el peso cero converge igual.
    verdad = _altura_verdadera()
    normal = _normal_de_altura(verdad).copy()
    inicio = 32 - lado // 2
    hueco = (slice(inicio, inicio + lado),) * 2
    normal[hueco] = (0.8, 0.0, -0.6)

    resultado = integrar(normal, bordes=bordes, ponderacion=Ponderacion.NZ)

    assert resultado.nz_bajo_piso == lado * lado
    assert resultado.iteraciones < 50  # medido: 7-8; sin el relleno, 296 o ``SinConvergenciaError``
    fuera = np.ones(verdad.shape, dtype=bool)
    fuera[hueco] = False
    # Medido: 0.9999 (8x8) y 0.989-0.992 (24x24); el hueco pide pendiente nula, no relieve inventado.
    assert _correlacion(resultado.altura[fuera], verdad[fuera]) > 0.97


@pytest.mark.parametrize("bordes", list(Bordes), ids=lambda b: b.value)
def test_en_un_campo_integrable_la_ponderada_coincide_con_la_uniforme(bordes: Bordes) -> None:
    # Si el campo ES un gradiente, cualquier ponderación positiva tiene el mismo mínimo: la ponderada no inventa nada.
    # Integrable según el borde: periódico sobre el toro; con Neumann, un coseno de derivada normal nula.
    normal = _normal_de_altura(_altura_verdadera()) if bordes is Bordes.PERIODICOS else _normal_del_coseno(64, 96, 3, 2)
    uniforme = integrar(normal, bordes=bordes)
    ponderada = integrar(normal, bordes=bordes, ponderacion=Ponderacion.NZ)

    escala = float(np.abs(uniforme.altura).max())
    assert float(np.abs(ponderada.altura - uniforme.altura).max()) < 1e-5 * escala
    assert abs(float(ponderada.altura.mean())) < 1e-12
    assert ponderada.iteraciones > 0
    assert uniforme.iteraciones == 0


@pytest.mark.parametrize("escalas", [(1.0, 1.0), (2.0, 0.5), (-1.0, 1.0), (1.0, -1.0)])
def test_la_ponderada_respeta_las_escalas_como_la_uniforme(escalas: tuple[float, float]) -> None:
    sx, sy = escalas
    normal = _normal_de_altura(_altura_verdadera(), sx, sy)
    uniforme = integrar(normal, bordes=Bordes.PERIODICOS, escala_x=sx, escala_y=sy)
    ponderada = integrar(normal, bordes=Bordes.PERIODICOS, escala_x=sx, escala_y=sy, ponderacion=Ponderacion.NZ)

    escala = float(np.abs(uniforme.altura).max())
    assert float(np.abs(ponderada.altura - uniforme.altura).max()) < 1e-5 * escala
    verdad = _altura_verdadera()
    assert float(np.abs(ponderada.altura - (verdad - verdad.mean())).max()) < 1e-5 * escala


@pytest.mark.parametrize("bordes", list(Bordes))
@pytest.mark.parametrize("forma", [(13, 18), (16, 19), (15, 17), (12, 14)])
def test_el_residuo_del_sistema_ponderado_cumple_la_tolerancia_en_el_espacio_real(
    bordes: Bordes, forma: tuple[int, int]
) -> None:
    """Rehace las ecuaciones normales con FFT completas, sin el precondicionador ni los productos del solver."""
    sx, sy = -2.0, 0.75
    normal = np.random.default_rng(205).normal(size=(*forma, 3))
    normal[..., 2] = np.abs(normal[..., 2]) + 0.25
    normal /= np.linalg.norm(normal, axis=2, keepdims=True)
    normal[3:7, 2:6] = (0.0, -1.0, 0.0)
    r = integrar(normal, bordes=bordes, escala_x=sx, escala_y=sy, ponderacion=Ponderacion.NZ)
    assert r.nz_bajo_piso == 16
    h = r.altura
    if bordes is Bordes.NEUMANN:
        filas, columnas = forma
        h = np.pad(h, ((0, filas), (0, columnas)), mode="symmetric")
        normal = np.pad(normal, ((0, filas), (0, columnas), (0, 0)), mode="symmetric")
        normal[:, columnas:, 0] *= -1.0
        normal[filas:, :, 1] *= -1.0

    nx, ny, nz = np.moveaxis(normal, -1, 0)
    definido = nz >= integrate.NZ_PISO_NUMERICO
    peso = np.where(definido, nz, nz[definido].mean())

    def divergencia(x: np.ndarray, y: np.ndarray) -> np.ndarray:
        return gradientes_espectrales(np, x, *forma)[0] + gradientes_espectrales(np, y, *forma)[1]

    dx, dy = gradientes_espectrales(np, h, *forma)
    objetivo = divergencia(-sx * nx * definido, -sy * ny * definido)
    observado = divergencia(sx**2 * peso * dx, sy**2 * peso * dy)
    assert np.linalg.norm(observado - objetivo) <= integrate.TOLERANCIA_RELATIVA * np.linalg.norm(objetivo)


@pytest.mark.parametrize("bordes", list(Bordes))
def test_el_gradiente_conjugado_evita_transformadas_redundantes(
    monkeypatch: pytest.MonkeyPatch, bordes: Bordes
) -> None:
    from unittest.mock import Mock

    ida = Mock(wraps=np.fft.rfft2)
    vuelta = Mock(wraps=np.fft.irfft2)
    monkeypatch.setattr(np.fft, "rfft2", ida)
    monkeypatch.setattr(np.fft, "irfft2", vuelta)
    r = integrar(_normal_con_un_pixel(-0.2), bordes=bordes, ponderacion=Ponderacion.NZ)
    assert r.iteraciones > 1
    # Dos derivadas por paso y sus adjuntas. Aparte solo se transforma el lado derecho y la altura final.
    assert ida.call_count <= 2 * r.iteraciones + 2
    assert vuelta.call_count <= 2 * r.iteraciones + 1


def test_los_nombres_de_los_algoritmos_ponderados_estan_congelados_y_se_informan() -> None:
    assert ALGORITMO_PONDERADO_PERIODICO == "normal_wls_nz_periodic_v1"
    assert ALGORITMO_PONDERADO_NEUMANN == "normal_wls_nz_neumann_v1"
    normal = _normal_de_altura(_altura_verdadera())
    vistos = {b: integrar(normal, bordes=b, ponderacion=Ponderacion.NZ).algoritmo for b in Bordes}
    assert vistos == {Bordes.PERIODICOS: ALGORITMO_PONDERADO_PERIODICO, Bordes.NEUMANN: ALGORITMO_PONDERADO_NEUMANN}
    assert {p.value for p in Ponderacion} == {"uniforme", "nz"}


@pytest.mark.parametrize("escala", [1e-308, -1e-170, 1e-160, 1e155, 1e308])
@pytest.mark.parametrize("eje", ["escala_x", "escala_y"])
def test_la_ponderada_rechaza_una_escala_cuyo_cuadrado_no_es_representable(eje: str, escala: float) -> None:
    with np.errstate(all="raise"), pytest.raises(EntradaInvalidaError, match=eje):
        integrar(_normal_con_un_pixel(-0.2), bordes=Bordes.PERIODICOS, ponderacion=Ponderacion.NZ, **{eje: escala})


def test_el_desborde_del_operador_se_avisa_sin_devolver_una_altura_parcial() -> None:
    with np.errstate(all="raise"), pytest.raises(SinConvergenciaError):
        integrar(_normal_con_un_pixel(-0.2), escala_x=1e153, bordes=Bordes.PERIODICOS, ponderacion=Ponderacion.NZ)


def test_la_ponderacion_por_defecto_es_la_uniforme_del_oraculo() -> None:
    # La uniforme sigue siendo Frankot–Chellappa (el oráculo de research); el producto pide la ponderada explícitamente.
    normal = _normal_de_altura(_altura_verdadera())
    assert integrar(normal, bordes=Bordes.PERIODICOS).algoritmo == integrate.ALGORITMO_PERIODICO


def test_si_ningun_pixel_esta_en_el_dominio_la_altura_es_plana() -> None:
    normal = np.zeros((8, 8, 3))
    normal[..., 0] = 1.0  # todo de canto: ningún píxel describe una altura
    resultado = integrar(normal, bordes=Bordes.PERIODICOS, ponderacion=Ponderacion.NZ)
    assert not np.any(resultado.altura)
    assert resultado.nz_bajo_piso == 64


def test_si_no_converge_falla_tipado_y_no_devuelve_una_altura_a_medias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(integrate, "MAX_ITERACIONES", 1)
    with pytest.raises(SinConvergenciaError, match="iteraciones"):
        integrar(_normal_con_un_pixel(-0.2), bordes=Bordes.PERIODICOS, ponderacion=Ponderacion.NZ)
    assert issubclass(SinConvergenciaError, integrate.IntegracionError)


@pytest.mark.parametrize("malo", ["nz", None, 1])
def test_una_ponderacion_invalida_se_rechaza(malo: object) -> None:
    with pytest.raises(EntradaInvalidaError, match="ponderacion"):
        integrar(_normal_de_altura(_altura_verdadera()), bordes=Bordes.PERIODICOS, ponderacion=malo)  # type: ignore[arg-type]


def test_la_tolerancia_y_el_tope_de_iteraciones_estan_congelados() -> None:
    # Guardas NUMÉRICAS, no umbrales de calidad: medidas sobre wrcitywall01 (2048², BC7 real), ver integrate.py.
    assert integrate.TOLERANCIA_RELATIVA == 1e-8
    assert integrate.MAX_ITERACIONES == 500


# ---------------------------------------------------------------------------
# Todos los llamadores de producto integran con la ponderación del producto
# ---------------------------------------------------------------------------

# (módulo relativo al paquete, función que llama a ``integrar``): lo que mide el gate y lo que se publica tienen que
# salir del MISMO integrador, o los umbrales derivados en ``experiments/medicion.py`` medirían otro algoritmo.
_LLAMADORES_DE_INTEGRAR = frozenset({("lote.py", "_medir"), ("experiments/medicion.py", "medir_textura")})


def _llamadas_a_integrar() -> dict[tuple[str, str], list[ast.Call]]:
    encontradas: dict[tuple[str, str], list[ast.Call]] = {}
    for archivo in sorted(_PAQUETE.rglob("*.py")):
        relativo = archivo.relative_to(_PAQUETE).as_posix()
        if relativo.startswith("research/") or relativo == "integrate.py":
            continue
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for funcion in ast.walk(arbol):
            if not isinstance(funcion, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for nodo in ast.walk(funcion):
                if isinstance(nodo, ast.Call) and (
                    (isinstance(nodo.func, ast.Name) and nodo.func.id == "integrar")
                    or (isinstance(nodo.func, ast.Attribute) and nodo.func.attr == "integrar")
                ):
                    encontradas.setdefault((relativo, funcion.name), []).append(nodo)
    return encontradas


def test_todo_llamador_de_producto_integra_con_la_ponderacion_del_producto() -> None:
    llamadas = _llamadas_a_integrar()
    assert set(llamadas) == _LLAMADORES_DE_INTEGRAR
    for sitio, nodos in llamadas.items():
        for nodo in nodos:
            argumento = next((k.value for k in nodo.keywords if k.arg == "ponderacion"), None)
            assert argumento is not None, f"{sitio} llama a integrar sin ponderacion= (la uniforme es solo el oráculo)"
            # El nombre canónico, importado directo o calificado (``integrate.PONDERACION_DEL_PRODUCTO``). Un literal
            # (``Ponderacion.NZ``) o un alias no cuentan: cambiar la del producto tiene que moverlos a todos a la vez.
            nombre = argumento.id if isinstance(argumento, ast.Name) else getattr(argumento, "attr", None)
            assert nombre == "PONDERACION_DEL_PRODUCTO", sitio
            filtro = next((k.value for k in nodo.keywords if k.arg == "filtro"), None)
            assert filtro is not None, sitio
            assert (
                ast.unparse(filtro)
                == {
                    ("lote.py", "_medir"): "parametros.filtro",
                    ("experiments/medicion.py", "medir_textura"): "filtro",
                }[sitio]
            ), sitio
