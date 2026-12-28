"""Recuento del ensayo NP-D2. Solo metadatos y mediciones de materiales CC0."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from statistics import median
from typing import Any

import pytest

from sky_claw.local.native_parallax import gates
from sky_claw.local.native_parallax.experiments import seleccion
from sky_claw.local.native_parallax.research import np_d2_corpus as corpus
from sky_claw.local.native_parallax.research import run_np_d2 as ensayo

_CARPETA = Path(__file__).resolve().parents[1] / "docs/design/research/native-parallax"
_D2 = _CARPETA / "np-d2-red-periodica.json"


@pytest.fixture(scope="module")
def registro() -> dict[str, Any]:
    crudo = _D2.read_bytes().replace(b"\r\n", b"\n")
    assert sha256(crudo).hexdigest() == "2bb235f7b37a1037251320b2098cf6ecbaabaf8e81691b5fca7c1eadc3791551"
    return json.loads(crudo)


def _filas(tabla: dict[str, Any]) -> list[dict[str, Any]]:
    return [dict(zip(tabla["columnas"], fila, strict=True)) for fila in tabla["filas"]]


def _casos(tabla: dict[str, Any]) -> list[seleccion.Caso]:
    return [seleccion.Caso(f["material"], f["puntaje"], f["red"] > ensayo.TOLERANCIA) for f in _filas(tabla)]


def test_la_reserva_no_comparte_materiales_familias_ni_imagenes_con_el_resto() -> None:
    materiales = corpus.leer_registro(_D2)
    por_grupo = {g: [m for m in materiales if m.grupo == g] for g in corpus.GRUPOS}
    assert {g: len(v) for g, v in por_grupo.items()} == {"reserva": 686, "calibracion": 390, "desarrollo": 1526}
    assert len({m.nombre for m in materiales}) == len({m.huella for m in materiales}) == len(materiales)
    familias = {g: {corpus.familia(m.nombre) for m in v} for g, v in por_grupo.items()}
    assert not familias["reserva"] & (familias["desarrollo"] | familias["calibracion"])
    assert not familias["calibracion"] & familias["desarrollo"]


def test_lo_ya_examinado_no_esta_en_la_reserva() -> None:
    """Ni los materiales de NP-D0b y NP-D1 ni otro color, corte o tamaño de ellos."""
    d0b = json.loads((_CARPETA / "np-d0b-matsynth-2026-12-27.json").read_bytes())
    d1 = json.loads((_CARPETA / "np-d1-coherencia.json").read_bytes())
    examinados = {r["fuente"]["material"] for r in d0b["registros"]} | set(d0b["exclusiones_previas"])
    examinados |= {d[k] for d in d0b["duplicados"] for k in ("descartada", "conservada")}
    examinados |= set(d1["fuentes"]) | set(d1["mediciones_reserva"]) | set(d1["filtrado_desarrollo"])
    assert len(examinados) == 435
    productos = {corpus.producto(n) for n in examinados}
    variantes = []
    for m in corpus.leer_registro(_D2):
        assert m.grupo == "desarrollo" or m.nombre not in examinados
        if m.grupo != "desarrollo" and corpus.producto(m.nombre) in productos:
            variantes.append(m.grupo)
    # Las diez de calibración se vieron después de medir y el informe las declara. En la reserva no queda ninguna.
    assert variantes == ["calibracion"] * 10


def test_cada_medicion_pertenece_a_su_grupo(registro: dict[str, Any]) -> None:
    grupo = {m.nombre: m.grupo for m in corpus.leer_registro(_D2)}
    for nombre, tabla in registro["mediciones"].items():
        filas = _filas(tabla)
        assert len({f["material"] for f in filas}) == len(filas)
        assert {grupo[f["material"]] for f in filas} == {nombre}


def test_el_corte_sale_de_desarrollo_y_calibracion(registro: dict[str, Any]) -> None:
    candidato = registro["candidato"]
    assert ensayo.huella_de(candidato) == registro["sha256_candidato"]
    casos = _casos(registro["mediciones"]["desarrollo"]) + _casos(registro["mediciones"]["calibracion"])
    reserva = sum(m.grupo == "reserva" for m in corpus.leer_registro(_D2))
    elegido = ensayo.elegir_corte(casos, [r["corte"] for r in candidato["recorrido"]], reserva)
    assert {k: elegido[k] for k in ("corte", "corte_mas_permisivo")} == {
        k: candidato[k] for k in ("corte", "corte_mas_permisivo")
    }
    assert [r["malos"] for r in elegido["recorrido"]] == [r["malos"] for r in candidato["recorrido"]]


def _aciertos(errores: list[float]) -> int:
    return sum(e <= ensayo.TOLERANCIA for e in errores)


def _cambios(antes: list[float], despues: list[float]) -> tuple[int, int]:
    """Cuántos casos pasan a cumplir y cuántos dejan de hacerlo."""
    pares = [(a <= ensayo.TOLERANCIA, d <= ensayo.TOLERANCIA) for a, d in zip(antes, despues, strict=True)]
    return pares.count((False, True)), pares.count((True, False))


@pytest.mark.parametrize(
    ("grupo", "aciertos", "medianas", "por_resolucion", "por_red"),
    [
        ("desarrollo", (606, 781, 845, 859), (0.0674, 0.0465, 0.0387, 0.0407), (252, 13), (66, 52)),
        ("calibracion", (126, 159, 172, 181), (0.0790, 0.0648, 0.0598, 0.0587), (50, 4), (15, 6)),
    ],
)
def test_resolucion_y_red(
    registro: dict[str, Any],
    grupo: str,
    aciertos: tuple[int, ...],
    medianas: tuple[float, ...],
    por_resolucion: tuple[int, int],
    por_red: tuple[int, int],
) -> None:
    filas = _filas(registro["mediciones"][grupo])
    columnas = [[f[c] for f in filas] for c in ("integrador_1k", "integrador_4k_sin_reducir", "base", "red")]
    assert tuple(map(_aciertos, columnas)) == aciertos
    assert [median(c) for c in columnas] == pytest.approx(medianas, abs=6e-5)
    assert _cambios(columnas[0], columnas[2]) == por_resolucion
    assert _cambios(columnas[2], columnas[3]) == por_red


def test_topes_con_la_referencia(registro: dict[str, Any]) -> None:
    filas = _filas(registro["topes"])
    esperado = {"bajas<8": 1026, "afin": 1124, "histograma": 1127, "bajas<32": 1160, "bajas<64": 1240}
    assert {c: _aciertos([f[c] for f in filas]) for c in esperado} == esperado
    base = {f["material"]: f["base"] for f in _filas(registro["mediciones"]["desarrollo"])}
    fallas = [f for f in filas if base[f["material"]] > ensayo.TOLERANCIA]
    recuperados = [f for f in fallas if f["afin"] <= ensayo.TOLERANCIA]
    assert (len(fallas), len(recuperados)) == (681, 279)
    assert sum(f["correlacion"] >= 0.95 for f in fallas) == 175
    assert sum(f["desvio_de_la_referencia"] <= 0.05 for f in recuperados) == 39


def test_cortes_publicados(registro: dict[str, Any]) -> None:
    recorrido = registro["candidato"]["recorrido"]
    assert registro["candidato"]["apto_para_reserva"] is False
    assert not any(r["aprobado"] for r in recorrido)
    assert min(r["cota"] for r in recorrido) == pytest.approx(0.0931, abs=5e-5)
    casos = sorted(
        _casos(registro["mediciones"]["desarrollo"]) + _casos(registro["mediciones"]["calibracion"]),
        key=lambda c: c.puntaje,
    )
    publicados = (
        (71, 5, 0.142),
        (112, 6, 0.103),
        (244, 15, 0.093),
        (449, 46, 0.129),
        (905, 178, 0.220),
        (1629, 618, 0.400),
    )
    for aceptados, malos, cota in publicados:
        assert sum(c.malo for c in casos[:aceptados]) == malos
        assert gates.cota_superior_binomial(malos, aceptados, 0.95) == pytest.approx(cota, abs=6e-4)
    total = sum(c.malo for c in casos)
    ideal = 1629 - (len(casos) - total)
    assert gates.cota_superior_binomial(ideal, 1629, 0.95) == pytest.approx(0.382, abs=6e-4)


def test_variantes_del_integrador(registro: dict[str, Any]) -> None:
    peso = _filas(registro["exponente_del_peso"])
    assert {c: _aciertos([f[c] for f in peso]) for c in peso[0] if c != "material"} == {
        "k=0": 28,
        "k=0.25": 30,
        "k=0.5": 31,
        "k=0.75": 32,
        "k=1": 35,
        "k=1.5": 31,
        "k=2": 31,
    }
    recorte = _filas(registro["percentiles"])
    assert len(recorte) == 500
    assert [_aciertos([f[c] for f in recorte]) for c in ("0/0", "0.05/0.05", "0.5/0.5", "2/2")] == [270, 164, 55, 34]


def test_normales_comprimidas(registro: dict[str, Any]) -> None:
    filas = _filas(registro["normales_comprimidas"])
    assert {c: _aciertos([f[c] for f in filas]) for c in filas[0] if c != "material"} == {
        "4K": 35,
        "4K bc7": 29,
        "4K bc3": 12,
        "2K": 26,
        "2K bc7": 24,
        "2K bc3": 10,
    }


def test_el_ensayo_no_publica_umbrales() -> None:
    assert gates.UMBRALES_VIGENTES is None
