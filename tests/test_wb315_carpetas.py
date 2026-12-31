"""El selector de carpetas del asistente de WB315. La lista real de unidades sólo se acredita en Windows."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from sky_claw.local.mo2 import wb315_carpetas as carpetas
from sky_claw.local.mo2.wb315_taller import PasoError
from tests.test_wb315_externo import _inventario


def _nombres(lugar):
    return [h.nombre for h in lugar.hijas]


def test_muestra_las_carpetas_en_orden_y_marca_las_que_parecen_una_copia(tmp_path):
    for nombre in ("beta/MO2", "beta/Skyrim SE", "beta/LOOT", "Alfa/MO2", "gama"):
        (tmp_path / nombre).mkdir(parents=True)
    (tmp_path / "archivo.txt").write_bytes(b"")
    antes = _inventario(tmp_path)
    lugar = carpetas.listar(f' "{tmp_path}" ')
    assert (lugar.ruta, lugar.padre) == (str(tmp_path), str(tmp_path.parent))
    assert [(h.nombre, h.copia) for h in lugar.hijas] == [("Alfa", False), ("beta", True), ("gama", False)]
    assert Path(lugar.hijas[1].ruta) == tmp_path / "beta" and not lugar.recortada
    assert _inventario(tmp_path) == antes


def test_desde_una_carpeta_se_puede_subir_hasta_la_lista_de_unidades(tmp_path, monkeypatch):
    monkeypatch.setattr(carpetas, "_unidades", lambda: [tmp_path.anchor])
    lugar = carpetas.listar(str(tmp_path))
    pasos = 0
    while lugar.padre is not None:
        lugar = carpetas.listar(lugar.padre)
        pasos += 1
    assert lugar.ruta == "" and _nombres(lugar) == [tmp_path.anchor] and pasos == len(tmp_path.parts)


def test_no_ofrece_enlaces_ni_carpetas_ocultas(tmp_path, monkeypatch):
    (tmp_path / "real").mkdir()
    (tmp_path / "$RECYCLE.BIN").mkdir()
    try:
        (tmp_path / "enlace").symlink_to(tmp_path / "real", target_is_directory=True)
    except OSError:
        pytest.skip("El sistema no permite crear enlaces")
    assert _nombres(carpetas.listar(str(tmp_path))) == ["real"]
    for atributo in (0x2, 0x4, 0x400):  # oculta, de sistema, junction
        monkeypatch.setattr(carpetas, "_atributos", lambda _entrada, valor=atributo: valor)
        assert _nombres(carpetas.listar(str(tmp_path))) == []


def test_una_carpeta_enorme_se_recorta_y_lo_dice(tmp_path, monkeypatch):
    monkeypatch.setattr(carpetas, "_TOPE", 3)
    for i in range(5):
        (tmp_path / f"c{i}").mkdir()
    lugar = carpetas.listar(str(tmp_path))
    assert _nombres(lugar) == ["c0", "c1", "c2"] and lugar.recortada


@pytest.mark.parametrize("ruta", ["relativa", "\\\\servidor\\recurso"])
def test_una_ruta_que_no_sirve_explica_que_escribir(ruta):
    with pytest.raises(PasoError, match="ruta completa"):
        carpetas.listar(ruta)


def test_una_carpeta_que_no_se_puede_leer_lo_dice(tmp_path, monkeypatch):
    with pytest.raises(PasoError, match="no se puede abrir"):
        carpetas.listar(str(tmp_path / "ausente"))

    def negar(_ruta):
        raise PermissionError(13, "denegado")

    monkeypatch.setattr(carpetas.os, "scandir", negar)
    with pytest.raises(PasoError, match="no se puede abrir"):
        carpetas.listar(str(tmp_path))


@pytest.mark.skipif(sys.platform == "win32", reason="Los tipos de unidad se simulan")
def test_en_windows_solo_ofrece_unidades_fijas(monkeypatch):
    """Simulación. C y E son discos, D es un DVD y Z una carpeta de red."""
    tipos = {"C:\\": 3, "D:\\": 5, "E:\\": 3, "Z:\\": 4}
    mascara = sum(1 << (ord(letra[0]) - 65) for letra in tipos)
    assert carpetas._fijas(mascara, tipos.__getitem__) == ["C:\\", "E:\\"]


@pytest.mark.skipif(sys.platform != "win32", reason="Consulta las unidades de Windows")
def test_en_windows_ofrece_las_unidades_de_esta_pc(tmp_path):
    lugar = carpetas.listar("")
    assert tmp_path.anchor in _nombres(lugar) and lugar.padre is None
