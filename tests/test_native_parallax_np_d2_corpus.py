"""NP-D2. Partición por familia y adquisición verificada de los materiales CC0."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from sky_claw.local.native_parallax.research import np_d2_corpus as corpus

_EVIDENCIA = Path(__file__).resolve().parents[1] / "docs/design/research/native-parallax"


def test_los_bloques_examinados_no_vuelven_a_una_muestra_reservada() -> None:
    grupos = corpus.bloques_por_grupo()
    assert {k: len(v) for k, v in grupos.items()} == {
        "reserva": 60,
        "calibracion": 60,
        "entrenamiento": 253,
        "examinados": 58,
    }
    assert len({b for g in grupos.values() for b in g}) == 431
    usados = {
        r["fuente"]["bloque"]
        for r in json.loads((_EVIDENCIA / "np-d0b-matsynth-2026-12-27.json").read_bytes())["registros"]
    }
    usados |= set(json.loads((_EVIDENCIA / "np-d1-coherencia.json").read_bytes())["plan"]["grupos"]["confirmacion"])
    de_entrenamiento = {b for b in usados if b.startswith("data/train-")}
    assert de_entrenamiento and de_entrenamiento <= set(grupos["examinados"])


@pytest.mark.parametrize(
    ("material", "esperada"),
    [
        ("PavingStones070B", "acg:paving_stones_070"),
        ("acg_paving_stones_070", "acg:paving_stones_070"),
        ("acg_paving_stones_070_b", "acg:paving_stones_070"),
        ("Bricks001", "acg:bricks_001"),
        ("cgbc_granite_008_large", "ms:cgbc_granite"),
        ("cgbc_granite_003", "ms:cgbc_granite"),
        ("st_wood_floor_12", "ms:st_wood_floor"),
    ],
)
def test_familia_une_las_variantes_entre_fuentes(material: str, esperada: str) -> None:
    assert corpus.familia(material) == esperada


def _png(campo: np.ndarray) -> bytes:
    salida = io.BytesIO()
    Image.fromarray(campo).save(salida, format="PNG")
    return salida.getvalue()


def _paquete() -> tuple[bytes, dict[str, bytes]]:
    normal = np.full((corpus.LADO, corpus.LADO, 3), (128, 200, 230), np.uint8)
    altura = np.arange(corpus.LADO**2, dtype=np.uint32).reshape(corpus.LADO, -1) // 17
    mapas = {
        "NormalGL": _png(normal),
        "Displacement": _png(altura.astype(np.uint16)),
        "Color": _png(np.full_like(normal, 90)),
    }
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w") as z:
        for k, v in mapas.items():
            z.writestr(f"X001_1K-PNG_{k}.png", v)
    return salida.getvalue(), mapas


def test_ambientcg_invierte_el_verde_y_verifica_la_huella(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    paquete, mapas = _paquete()
    monkeypatch.setattr(corpus, "pedir", lambda url, cabeceras=None: (paquete, {}))
    huella = corpus.huella_combinada({k: corpus._sha256(v) for k, v in mapas.items()})
    bueno = corpus.Material("X001", "desarrollo", -1, -1, huella)
    malo = corpus.Material("X002", "desarrollo", -1, -1, "0" * 64)
    assert list(corpus.adquirir([bueno, malo], tmp_path)) == [("X001", "ok"), ("X002", "HuellaDistintaError: X002")]
    assert not (tmp_path / "X002.npz").exists()
    campos = corpus.leer(tmp_path / "X001.npz")
    assert campos.normal[0, 0, 1] < 0 < campos.normal[0, 0, 2]
    np.testing.assert_allclose(np.linalg.norm(campos.normal, axis=2), 1.0, atol=1e-12)
    assert 0 <= campos.altura.min() < campos.altura.max() <= 1
    assert list(corpus.adquirir([bueno], tmp_path)) == [("X001", "ya")]


@pytest.mark.parametrize("url", ["http://ambientcg.com/x", "file:///etc/passwd", "https://u:p@ambientcg.com/x"])
def test_solo_https_sin_credenciales(url: str) -> None:
    with pytest.raises(corpus.DescargaError):
        corpus.pedir(url)
