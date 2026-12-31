"""Reproduce los conteos reservados con huellas y mediciones. No descarga datos ni abre texturas del juego."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import pytest

from sky_claw.local.native_parallax import gates
from sky_claw.local.native_parallax.bench import matsynth
from sky_claw.local.native_parallax.experiments import calibracion, revision
from sky_claw.local.native_parallax.integrate import Bordes, FiltroDeIntegracion

EVIDENCIA = Path(__file__).resolve().parents[1] / "docs/design/research/native-parallax/np-d0b-matsynth-2026-12-27.json"


def test_el_ensayo_se_puede_recontar_sin_aceptar_ningun_mapa_por_esa_razon():
    datos = json.loads(EVIDENCIA.read_bytes())
    assert datos["revision"] == matsynth.REVISION
    assert datos["sha256_ficha"] == matsynth.SHA256_FICHA
    assert datos["convencion"] == "opengl"
    assert datos["reduccion"] == matsynth.VERSION_REDUCCION
    assert datos["medicion"] == "np-x0b.v2"  # El registro histórico precede al cambio del integrador.
    assert datos["version_de_metricas"] == gates.VERSION_DE_METRICAS
    filas = datos["registros"]
    assert len(filas) == 239
    assert Counter(f["uso"] for f in filas) == {"validacion": 58, "reserva": 89, "derivacion": 92}
    assert [f["uso"] for f in filas] == ["validacion"] * 58 + ["reserva"] * 89 + ["derivacion"] * 92
    registros = []
    muestras = {"validacion": [], "reserva": [], "derivacion": []}
    for f in filas:
        assert f["licencia"] == "CC0"
        fuente = matsynth.Fuente(**f["fuente"])
        assert fuente.bloque.startswith("data/test-") == (f["uso"] == "validacion")
        r = matsynth.Registro(fuente, f["sha256_normal_reducida"], f["sha256_altura_reducida"])
        registros.append(r)
        medida = f["medicion"]
        if medida is None:
            continue
        if medida["sin_rango"]:
            assert medida["error_de_altura"] is None
        m = revision.Medicion(
            fuente.material,
            "matsynth_1024",
            Bordes.PERIODICOS,
            False,
            gates.MetricasDeCalidad(**medida["metricas"]),
            medida["error_de_altura"],
        )
        muestras[f["uso"]].append(calibracion.Observacion(r, m))
    unicas, repetidas = matsynth.seleccionar(registros)
    assert [
        {"descartada": d.descartada.fuente.material, "conservada": d.conservada.fuente.material, "motivo": d.campo}
        for d in repetidas
    ] == datos["duplicados"]
    assert matsynth.huella_corpus(unicas) == datos["huella_union"]
    assert tuple(x.registro for casos in muestras.values() for x in casos) == unicas
    assert {k: matsynth.huella_corpus(x.registro for x in v) for k, v in muestras.items()} == datos["huellas"]
    prueba = muestras["validacion"] + muestras["reserva"]
    ensayo = calibracion.Ensayo(
        muestras["derivacion"],
        (x.registro for x in prueba),
        cuantil=0.95,
        tolerancia_de_altura=0.05,
        signo_esperado=1,
        confianza=0.95,
        tasa_de_revision_maxima=0.15,
    )
    # La medición histórica precede al filtro de coherencia. Su ausencia tiene un único significado.
    assert asdict(ensayo) == {**datos["ensayo"], "filtro": FiltroDeIntegracion.NINGUNO}
    assert (
        gates.huella_del_candidato(gates.VERSION_DE_METRICAS, 1, ensayo.candidato.limites) == datos["huella_candidato"]
    )
    resultado = ensayo.evaluar(prueba)
    assert asdict(resultado.reporte.total) == datos["conteo_reservado"]
    assert resultado.cota_superior == pytest.approx(datos["cota_superior"], abs=1e-12, rel=0)
    assert resultado.cota_ideal == pytest.approx(datos["cota_ideal"], abs=1e-12, rel=0)
    assert ensayo.candidato.validacion is None
