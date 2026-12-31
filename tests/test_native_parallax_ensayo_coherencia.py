"""Recuento de la prueba de coherencia. Solo metadatos y mediciones públicas de materiales CC0."""

from __future__ import annotations

import json
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from statistics import median

import pytest

from sky_claw.local.native_parallax import gates
from sky_claw.local.native_parallax.bench import matsynth
from sky_claw.local.native_parallax.experiments import calibracion, revision
from sky_claw.local.native_parallax.integrate import (
    ALGORITMO_COHERENCIA_PERIODICO,
    ALGORITMO_PONDERADO_PERIODICO,
    Bordes,
    FiltroDeIntegracion,
)

_EVIDENCIA = Path(__file__).resolve().parents[1] / "docs/design/research/native-parallax"
_D0B = _EVIDENCIA / "np-d0b-matsynth-2026-12-27.json"
_D1 = _EVIDENCIA / "np-d1-coherencia.json"
_HUELLA_PREVIA = "df9c4b7e4c0a2e940d46f896b06109f3f31596d5a1c64935b38ee8e02e2cdbf2"


def _huella(valor):
    crudo = json.dumps(valor, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return sha256(crudo.encode("utf-8")).hexdigest()


def _registro(d):
    return matsynth.Registro(matsynth.Fuente(**d["fuente"]), d["sha256_normal_reducida"], d["sha256_altura_reducida"])


def _observacion(registro, medida, filtro):
    assert medida["sin_rango"] is (medida["error_de_altura"] is None)
    m = revision.Medicion(
        registro.fuente.material,
        "matsynth_1024",
        Bordes.PERIODICOS,
        False,
        gates.MetricasDeCalidad(**medida["metricas"]),
        medida["error_de_altura"],
        filtro=filtro,
    )
    return calibracion.Observacion(registro, m)


def _error(d):
    return 1.0 if d["sin_rango"] else d["error_de_altura"]


def _comparar(control, nueva, resumen):
    assert len(control) == len(nueva) == resumen["n"]
    for serie, clave in [(control, "base"), (nueva, "coherencia")]:
        assert resumen[clave]["buenas"] == sum(e <= 0.05 for e in serie)
        assert resumen[clave]["mediana"] == pytest.approx(median(serie), abs=1e-12, rel=0)
        assert resumen[clave]["media"] == pytest.approx(sum(serie) / len(serie), abs=1e-12, rel=0)
    pares = list(zip(control, nueva, strict=True))
    assert resumen["recuperadas"] == sum(a > 0.05 >= b for a, b in pares)
    assert resumen["perdidas"] == sum(a <= 0.05 < b for a, b in pares)
    assert resumen["mejoran"] == sum(a - b > 1e-6 for a, b in pares)
    assert resumen["empeoran"] == sum(b - a > 1e-6 for a, b in pares)
    assert resumen["empate"] == sum(abs(b - a) <= 1e-6 for a, b in pares)


def _desarrollo(d):
    anterior = json.loads(_D0B.read_bytes())
    assert sha256(_D0B.read_bytes().replace(b"\r\n", b"\n")).hexdigest() == d["sha256_d0b"]
    anteriores = {r["fuente"]["material"]: r for r in anterior["registros"]}
    ids = [
        n
        for n, r in anteriores.items()
        if r["medicion"] is not None and r["fuente"]["bloque"].startswith("data/train-")
    ]
    ids.sort(key=lambda n: sha256(f"np-d1-dev\n{n}".encode()).digest())
    assert len(ids) == 176
    assert ids == d["seleccion"]["desarrollo"]
    assert set(ids) == set(d["filtrado_desarrollo"])
    return anteriores, ids


def test_los_bloques_y_el_candidato_se_fijaron_por_huella_y_la_reserva_no_repite_imagenes():
    crudo = _D1.read_bytes().replace(b"\r\n", b"\n")
    assert sha256(crudo).hexdigest() == "d44f09821dd5a44e3b14860c3a93a8a8a0abba729533c3ad271daad8ed090e36"
    d = json.loads(crudo)
    anteriores, ids = _desarrollo(d)
    assert d["revision"] == matsynth.REVISION
    assert d["sha256_ficha"] == matsynth.SHA256_FICHA
    assert d["reduccion"] == matsynth.VERSION_REDUCCION
    assert d["convencion"] == "opengl"
    assert d["medicion"] == "np-x0b.v2"  # El registro histórico precede al cambio del integrador.
    assert d["version_de_metricas"] == gates.VERSION_DE_METRICAS
    assert _huella(d["candidato"]) == _HUELLA_PREVIA == d["confirmacion"]["sha256_congelado"]
    sel = d["seleccion"]
    assert _huella(sel) == d["candidato"]["datos"]
    for nombre in ("protocolo", "aclaracion"):
        assert _huella(d["plan" if nombre == "protocolo" else nombre]) == sel[nombre] == d["candidato"][nombre]
    bloques = [f"data/train-{i:05d}-of-00431.parquet" for i in range(431)]
    # La selección original precedía al filtrado de licencias y duplicados.
    bloques.sort(key=lambda n: sha256(f"Sky-Claw-MatSynth-d0b-v1\n{n}".encode()).digest())
    nuevos = sorted(bloques[26:], key=lambda n: sha256(f"Sky-Claw-MatSynth-d1-v1\n{n}".encode()).digest())[:32]
    assert d["plan"]["grupos"] == {"confirmacion": nuevos}
    reserva = {_registro(r).fuente.material: _registro(r) for r in sel["reserva"]}
    assert len(reserva) == len(sel["reserva"]) == 194
    assert {r.fuente.bloque for r in reserva.values()} <= set(nuevos)
    assert set(d["fuentes"]) == set(reserva)
    assert {f["licencia"] for f in d["fuentes"].values()} == {"CC0"}
    assert matsynth.huella_corpus(_registro(anteriores[n]) for n in ids) == sel["huella_de_desarrollo"]
    partes = sel["particiones"]
    assert {u: len(x["materiales"]) for u, x in partes.items()} == {"principal": 122, "sensibilidad": 179}
    principal = partes["principal"]["materiales"]
    conjunto = partes["sensibilidad"]["materiales"]
    assert set(conjunto) == set(d["mediciones_reserva"])
    assert principal == [n for n in conjunto if d["fuentes"][n]["proveedor"] not in {"texturecan", "sharetextures"}]
    for conjunto_ensayado in partes.values():
        excluidos = {r["material"] for r in conjunto_ensayado["exclusiones"]}
        assert conjunto_ensayado["materiales"] == [n for n in reserva if n not in excluidos]
        assert (
            matsynth.huella_corpus(reserva[n] for n in conjunto_ensayado["materiales"]) == conjunto_ensayado["huella"]
        )
    viejos, _ = matsynth.seleccionar(_registro(r) for r in anteriores.values())
    matsynth.huella_corpus([*viejos, *(reserva[n] for n in conjunto)])


def test_la_eleccion_en_desarrollo_preserva_los_aciertos_y_coincide_con_el_producto():
    d = json.loads(_D1.read_bytes())
    anteriores, ids = _desarrollo(d)
    control = [_error(anteriores[n]["medicion"]) for n in ids]
    filtrado = [_error(d["filtrado_desarrollo"][n]) for n in ids]
    _comparar(control, filtrado, d["desarrollo"])
    tabla = d["barrido"]
    assert set(tabla) == {f"o{o}a{a}k{k}" for o in (1, 2) for a in (1, 2) for k in (1, 2, 4, 8, 16)}
    aciertos = {modo: {i for i, x in enumerate(serie) if x <= 0.05} for modo, serie in tabla.items()}
    previos = {i for i, x in enumerate(control) if x <= 0.05}
    maximo = max(len(s) for s in aciertos.values())
    assert (len(previos), maximo) == (41, 46)
    assert [m for m, s in aciertos.items() if len(s) == maximo and s >= previos] == ["o1a2k2"]
    assert filtrado == pytest.approx(tabla["o1a2k2"], abs=1e-8, rel=0)


@pytest.mark.parametrize("uso", ["principal", "sensibilidad"])
def test_recalcular_el_ensayo_con_la_reserva_intacta_no_habilita_la_autoaceptacion(uso):
    d = json.loads(_D1.read_bytes())
    anteriores, ids = _desarrollo(d)
    reserva = {r["fuente"]["material"]: _registro(r) for r in d["seleccion"]["reserva"]}
    prueba = d["seleccion"]["particiones"][uso]["materiales"]
    resultados = d["confirmacion"]
    filtros = d["candidato"]["filtros"]
    assert filtros == {"ninguno": ALGORITMO_PONDERADO_PERIODICO, "coherencia": ALGORITMO_COHERENCIA_PERIODICO}
    errores = {}
    for filtro in FiltroDeIntegracion:
        k = filtro.value
        fuente = [
            anteriores[n]["medicion"] if filtro is FiltroDeIntegracion.NINGUNO else d["filtrado_desarrollo"][n]
            for n in ids
        ]
        assert _huella(fuente) == d["candidato"]["errores_desarrollo"][k]
        derivacion = [_observacion(_registro(anteriores[n]), x, filtro) for n, x in zip(ids, fuente, strict=True)]
        ensayo = calibracion.Ensayo(
            derivacion,
            (reserva[n] for n in prueba),
            cuantil=0.95,
            tolerancia_de_altura=0.05,
            signo_esperado=1,
            confianza=0.95,
            tasa_de_revision_maxima=0.15,
        )
        assert {**asdict(ensayo), "filtro": ensayo.filtro.value} == d["candidato"]["ensayos"][uso][k]
        medidos = [d["mediciones_reserva"][n][k] for n in prueba]
        errores[k] = [_error(m) for m in medidos]
        resultado = ensayo.evaluar(_observacion(reserva[n], m, filtro) for n, m in zip(prueba, medidos, strict=True))
        esperado = resultados["resultados"][uso][k]
        assert asdict(resultado.reporte.total) == esperado["conteo"]
        assert sorted(caso for caso, _ in resultado.reporte.falsos_aceptos) == esperado["errores"]
        assert resultado.cota_superior == pytest.approx(esperado["cota_superior"], abs=1e-12, rel=0)
        assert resultado.cota_ideal == pytest.approx(esperado["cota_ideal"], abs=1e-12, rel=0)
        assert ensayo.candidato.validacion is None
    _comparar(errores["ninguno"], errores["coherencia"], resultados["estadisticas"][uso])
