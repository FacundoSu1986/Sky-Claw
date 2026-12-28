"""NP-D2. Selector, congelado y candado de la reserva. No necesita torch."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from sky_claw.local.native_parallax.research import run_np_d2 as ensayo


def _medicion(i: int, azar: np.random.Generator, *, dificil: float) -> dict[str, Any]:
    """El error real crece con ``q`` y el resto de los rasgos es ruido."""
    rasgos = {k: float(azar.uniform(0.01, 1)) for k in ensayo.RASGOS_LOGARITMICOS}
    rasgos |= {k: float(azar.normal()) for k in ensayo.RASGOS_LINEALES}
    rasgos["q"] = dificil
    return {"material": f"Mat{i:04d}", "base": 0.1, "red": float(0.05 * math.exp(dificil)), "rasgos": rasgos}


def _muestra(n: int, semilla: int, inicio: int = 0) -> list[dict[str, Any]]:
    azar = np.random.default_rng(semilla)
    return [_medicion(inicio + i, azar, dificil=float(azar.normal(0.3, 1))) for i in range(n)]


def test_el_selector_ordena_y_su_gradiente_se_anula() -> None:
    muestra = _muestra(400, 0)
    x = ensayo._matriz(muestra)
    malo = np.array([m["red"] > 0.05 for m in muestra], dtype=float)
    s = ensayo.ajustar_selector(x, malo, penalizacion=3.0)
    p = ensayo.puntuar(s, x)
    assert p[malo == 0].mean() < 0.2 < 0.8 < p[malo == 1].mean()
    z = (x - np.asarray(s["media"])) / np.asarray(s["desvio"])
    np.testing.assert_allclose(z.T @ (p - malo) + 3.0 * np.asarray(s["pesos"][1:]), 0, atol=1e-6)
    assert abs((p - malo).sum()) < 1e-6


def test_los_puntajes_de_desarrollo_no_usan_la_propia_familia(monkeypatch: pytest.MonkeyPatch) -> None:
    muestra = _muestra(200, 1)
    vistos: list[int] = []
    original = ensayo.ajustar_selector

    def espia(x: np.ndarray, malo: np.ndarray, **k: Any) -> dict[str, list[float]]:
        vistos.append(len(x))
        return original(x, malo, **k)

    monkeypatch.setattr(ensayo, "ajustar_selector", espia)
    ensayo.puntajes_fuera_de_pliegue(muestra)
    assert len(vistos) == 5 and sum(200 - v for v in vistos) == 200


def test_congelar_elige_un_corte_aprobado_y_no_ve_la_reserva() -> None:
    c = ensayo.congelar(_muestra(1200, 2), _muestra(400, 3, 5000), 700)
    aprobados = [r for r in c["recorrido"] if r["aprobado"]]
    assert c["corte"] in [r["corte"] for r in aprobados]
    assert all(r["cota"] <= 0.05 for r in aprobados)
    assert max(r["corte"] for r in aprobados) == c["corte_mas_permisivo"]
    assert "reserva" not in json.dumps(c)


def test_congelar_sin_senal_no_ofrece_corte() -> None:
    azar = np.random.default_rng(4)
    muestra = _muestra(600, 5)
    for m in muestra:
        m["red"] = 0.2 if azar.random() < 0.7 else 0.01
    c = ensayo.congelar(muestra[:450], muestra[450:], 700)
    assert c["corte"] is None and c["corte_mas_permisivo"] is None


def test_probabilidad_de_confirmar() -> None:
    assert ensayo.probabilidad_de_confirmar(0, 0, 100, 700) == 0
    # 50 aceptados esperados en la reserva: ni con cero errores se llega a la cota del 5 %.
    assert ensayo.probabilidad_de_confirmar(0, 100, 1400, 700) == 0
    assert 0.9 < ensayo.probabilidad_de_confirmar(0, 1000, 1400, 700) <= 1
    assert ensayo.probabilidad_de_confirmar(5, 200, 1000, 700) < ensayo.probabilidad_de_confirmar(1, 200, 1000, 700)


def _argumentos(tmp_path: Path, **cambios: Any) -> argparse.Namespace:
    base = {
        "salida": tmp_path / "medicion.json",
        "pesos": tmp_path,
        "dispositivo": "cpu",
        "grupo": "reserva",
        "congelado": None,
        "datos": tmp_path,
        "registro": tmp_path / "registro.json",
        "parte": 0,
        "partes": 1,
    }
    return argparse.Namespace(**(base | cambios))


def test_la_reserva_exige_el_candidato_congelado(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ensayo, "_cargar_redes", lambda *_: ([], {"pliegue-0.pt": "a" * 64}, True))
    with pytest.raises(SystemExit, match="congelado"):
        ensayo._orden_medir(_argumentos(tmp_path))
    otro = tmp_path / "candidato.json"
    otro.write_text(json.dumps({"pesos": {"pliegue-0.pt": "b" * 64}}), encoding="utf-8")
    with pytest.raises(SystemExit, match="no son las del candidato"):
        ensayo._orden_medir(_argumentos(tmp_path, congelado=otro))


def test_no_se_mide_dos_veces_la_misma_salida(tmp_path: Path) -> None:
    (tmp_path / "medicion.json").write_text("[]", encoding="utf-8")
    with pytest.raises(SystemExit, match="una sola vez"):
        ensayo._orden_medir(_argumentos(tmp_path))
