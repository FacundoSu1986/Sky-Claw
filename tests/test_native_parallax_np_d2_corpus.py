"""NP-D2. Partición por familia y adquisición verificada de los materiales CC0."""

from __future__ import annotations

import io
import json
import zipfile
from collections import Counter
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


def _paquete(lado: int, mapas: tuple[str, ...]) -> tuple[bytes, dict[str, bytes]]:
    y, x = np.mgrid[0:lado, 0:lado] / lado
    v = np.stack((-0.5 * np.cos(2 * np.pi * x), 0.3 * np.sin(4 * np.pi * y) + 0.2, np.ones_like(x)), axis=-1)
    v /= np.linalg.norm(v, axis=-1, keepdims=True)
    normal = np.round((v * 0.5 + 0.5) * 255).astype(np.uint8)
    altura = np.arange(lado**2, dtype=np.uint32).reshape(lado, -1) * 60000 // lado**2
    todos = {"NormalGL": normal, "Displacement": altura.astype(np.uint16), "Color": np.full_like(normal, 90)}
    crudos = {k: _png(todos[k]) for k in mapas}
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w") as z:
        for k, crudo in crudos.items():
            z.writestr(f"X001_{k}.png", crudo)
    return salida.getvalue(), crudos


def test_ambientcg_integra_el_original_y_verifica_las_huellas(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    chico, mapas = _paquete(corpus.LADO, ("NormalGL", "Displacement", "Color"))
    grande, mapas_4k = _paquete(2 * corpus.LADO, ("NormalGL", "Displacement"))
    monkeypatch.setattr(corpus, "pedir", lambda url, cabeceras=None: (grande if "_4K-" in url else chico, {}))
    huella = corpus.huella_combinada({k: corpus._sha256(v) for k, v in mapas.items()})
    huella_4k = corpus.huella_combinada({k: corpus._sha256(v) for k, v in mapas_4k.items()})
    materiales = [
        corpus.Material("X001", "desarrollo", -1, -1, huella, huella_4k),
        corpus.Material("X002", "desarrollo", -1, -1, "0" * 64, huella_4k),
        corpus.Material("X003", "desarrollo", -1, -1, huella, "0" * 64),
    ]
    assert list(corpus.adquirir(materiales, tmp_path)) == [
        ("X001", "ok"),
        ("X002", "HuellaDistintaError: X002"),
        ("X003", "HuellaDistintaError: X003"),
    ]
    assert [r.name for r in tmp_path.iterdir()] == ["X001.npz"]
    campos = corpus.leer(tmp_path / "X001.npz")
    assert campos.normal[..., 1].mean() < 0 < campos.normal[..., 2].min()  # el verde publicado es positivo en promedio
    np.testing.assert_allclose(np.linalg.norm(campos.normal, axis=2), 1.0, atol=1e-12)
    assert 0 <= campos.altura.min() < campos.altura.max() <= 1
    x = np.arange(corpus.LADO) / corpus.LADO
    assert np.corrcoef(campos.base.mean(0), np.sin(2 * np.pi * x))[0, 1] > 0.999
    assert list(corpus.adquirir(materiales[:1], tmp_path)) == [("X001", "ya")]


@pytest.mark.parametrize("url", ["http://ambientcg.com/x", "file:///etc/passwd", "https://u:p@ambientcg.com/x"])
def test_solo_https_sin_credenciales(url: str) -> None:
    with pytest.raises(corpus.DescargaError):
        corpus.pedir(url)


def test_el_reparto_cubre_todo_una_vez_y_no_divide_bloques() -> None:
    materiales = [corpus.Material(f"X{i:03d}", "desarrollo", -1, -1, "") for i in range(50)]
    materiales += [corpus.Material(f"acg_x_{i}", "desarrollo", i // 5, i % 5, "") for i in range(50)]
    partes = [corpus.repartir(materiales, i, 4) for i in range(4)]
    assert sorted(m.nombre for p in partes for m in p) == sorted(m.nombre for m in materiales)
    bloques = [{m.bloque for m in p if m.bloque >= 0} for p in partes]
    assert sum(len(b) for b in bloques) == 10
    with pytest.raises(ValueError, match="parte"):
        corpus.repartir(materiales, 4, 4)


@pytest.mark.parametrize(
    ("material", "otro", "iguales"),
    [
        ("acg_concrete_042_b", "acg_concrete_042_a", True),
        ("Concrete042C", "acg_concrete_042_a", True),
        ("st_fabric_061_001", "st_fabric_061_004", True),
        ("cgbc_granite_004_small", "cgbc_granite_004", True),
        ("tc_tiles_001", "tc_tiles_003", False),
        ("Concrete042C", "Concrete043", False),
    ],
)
def test_producto_une_variantes_y_separa_numeros(material: str, otro: str, iguales: bool) -> None:
    assert (corpus.producto(material) == corpus.producto(otro)) is iguales


def test_un_mapa_descomunal_se_rechaza_sin_descomprimirlo(monkeypatch: pytest.MonkeyPatch) -> None:
    paquete = io.BytesIO()
    with zipfile.ZipFile(paquete, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("X001_4K-PNG_NormalGL.png", b"\0" * 5000)
    monkeypatch.setattr(corpus, "pedir", lambda url, cabeceras=None: (paquete.getvalue(), {}))
    monkeypatch.setattr(corpus, "MAXIMO_POR_MAPA", 4999)
    monkeypatch.setattr(zipfile.ZipFile, "read", lambda *_: pytest.fail("no se tenía que descomprimir"))
    with pytest.raises(corpus.DescargaError, match="NormalGL"):
        corpus._paquete_de_ambientcg("X001", "4K", ("NormalGL",), "")


def test_los_pliegues_son_los_que_usaron_las_redes_publicadas() -> None:
    """Otro reparto haría medir materiales de desarrollo con una red publicada que los vio al entrenar."""
    from sky_claw.local.native_parallax.research.run_np_d2 import REGISTRO

    familias = [corpus.familia(m.nombre) for m in corpus.leer_registro(REGISTRO) if m.grupo == "desarrollo"]
    assert Counter(corpus.pliegue(f) for f in familias) == {0: 359, 1: 369, 2: 419, 3: 379}
