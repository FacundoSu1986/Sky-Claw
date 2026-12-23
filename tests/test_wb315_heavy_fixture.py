"""Relleno neutral del escenario de laboratorio `merge-heavy` (timeout-active determinista).

Propiedades que se anclan:
* el relleno son registros NUEVOS (FormIDs propios del plugin): no hace override de nada, así que no altera el parche;
* el resultado es determinista y su hash está pineado (un cambio de N o del formato rompe el test a propósito);
* la base de entrada es la del catálogo validado (hash pineado): cualquier otra se rechaza;
* el tamaño tiene un techo: a N = 60 000 el motor se cayó (0xC0000005) en la medición H8.
"""

from __future__ import annotations

import hashlib
import pathlib
import struct

import pytest

from sky_claw.local.mo2 import wb315_heavy_fixture as heavy

BASE = pathlib.Path(__file__).parent / "fixtures/wb315_ll/merge/SkyClawListBase.esp"
FIRMAS = (b"LVLI", b"LVLN", b"LVSP")
ORIGINALES = {b"LVLI": 0x01000800, b"LVLN": 0x01000801, b"LVSP": 0x01000802}


def _recorrer(datos: bytes) -> dict[str, object]:
    """Oráculo independiente del generador: camina TES4 + GRUPs y valida los tamaños declarados."""
    firma, tamano, *_ = struct.unpack_from("<4sIIIIHH", datos, 0)
    assert firma == b"TES4"
    cabecera = datos[24 : 24 + tamano]
    subs: dict[bytes, list[bytes]] = {}
    pos = 0
    while pos < len(cabecera):
        sub, largo = struct.unpack_from("<4sH", cabecera, pos)
        subs.setdefault(sub, []).append(cabecera[pos + 6 : pos + 6 + largo])
        pos += 6 + largo
    assert pos == len(cabecera)
    grupos: dict[bytes, list[tuple[int, bytes]]] = {}
    pos = 24 + tamano
    while pos < len(datos):
        grup, largo_grupo, etiqueta, tipo, _a, _b = struct.unpack_from("<4sI4sIII", datos, pos)
        assert grup == b"GRUP" and tipo == 0
        fin = pos + largo_grupo
        assert fin <= len(datos), "el tamaño del GRUP excede el archivo"
        registros: list[tuple[int, bytes]] = []
        r = pos + 24
        while r < fin:
            sig, tam, _flags, fid, _vc, _ver, _unk = struct.unpack_from("<4sIIIIHH", datos, r)
            assert sig == etiqueta
            registros.append((fid, datos[r : r + 24 + tam]))
            r += 24 + tam
        assert r == fin, "los registros no suman el tamaño del GRUP"
        grupos[etiqueta] = registros
        pos = fin
    assert pos == len(datos)
    return {"subs": subs, "grupos": grupos}


@pytest.fixture(scope="module")
def original() -> bytes:
    return BASE.read_bytes()


def test_agrega_n_registros_nuevos_por_firma_y_conserva_los_originales_verbatim(original):
    base = _recorrer(original)
    pesado = _recorrer(heavy.build_heavy_base(original, 7))
    assert set(pesado["grupos"]) == set(FIRMAS)  # type: ignore[arg-type]
    for firma in FIRMAS:
        antes = base["grupos"][firma]  # type: ignore[index]
        despues = pesado["grupos"][firma]  # type: ignore[index]
        assert len(despues) == len(antes) + 7
        assert despues[: len(antes)] == antes  # el registro original, byte a byte y en primer lugar


def test_los_registros_nuevos_son_propios_unicos_y_no_colisionan(original):
    pesado = _recorrer(heavy.build_heavy_base(original, 25))
    vistos: set[int] = set()
    for firma in FIRMAS:
        nuevos = [fid for fid, _ in pesado["grupos"][firma][1:]]  # type: ignore[index]
        assert len(nuevos) == 25
        for fid in nuevos:
            assert fid >> 24 == 1  # índice del propio plugin: NO es override de ningún master
            assert fid & 0xFFFFFF >= heavy.FILL_FORMID_START
            assert fid not in ORIGINALES.values()
            assert fid not in vistos  # únicos entre firmas y dentro de cada una
            vistos.add(fid)


def test_los_registros_nuevos_clonan_las_entradas_del_original_con_otro_edid(original):
    pesado = _recorrer(heavy.build_heavy_base(original, 3))
    for firma in FIRMAS:
        original_registro = pesado["grupos"][firma][0][1]  # type: ignore[index]
        nuevo = pesado["grupos"][firma][1][1]  # type: ignore[index]
        assert nuevo != original_registro
        assert b"SkyClawFill" + firma in nuevo
        assert original_registro[24:].count(b"LVLO") == nuevo[24:].count(b"LVLO")


def test_la_cabecera_declara_el_conteo_de_registros(original):
    n = 11
    pesado = _recorrer(heavy.build_heavy_base(original, n))
    _version, cuenta, siguiente = struct.unpack("<fII", pesado["subs"][b"HEDR"][0])  # type: ignore[index]
    assert cuenta == 6 + 3 * n  # 3 registros + 3 grupos originales + los nuevos
    assert siguiente >= heavy.FILL_FORMID_START + 3 * n
    assert pesado["subs"][b"MAST"] == [b"Skyrim.esm\x00"]  # type: ignore[index]  # ningún master nuevo


def test_es_determinista_y_depende_de_n(original):
    assert heavy.build_heavy_base(original, 9) == heavy.build_heavy_base(original, 9)
    assert heavy.build_heavy_base(original, 9) != heavy.build_heavy_base(original, 10)


def test_el_escenario_pesado_tiene_hash_pineado(original):
    datos = heavy.build_heavy_base(original, heavy.HEAVY_PER_SIGNATURE)
    assert hashlib.sha256(datos).hexdigest() == heavy.HEAVY_BASE_SHA256
    assert len(datos) > 5_000_000  # tamaño de orden de megabytes: el motivo de existir del escenario


def test_el_parser_del_proyecto_lee_el_plugin_pesado(original, tmp_path):
    from sky_claw.local.tools.plugin_semantic_compare import leer_estructura

    ruta = tmp_path / "pesado.esp"
    ruta.write_bytes(heavy.build_heavy_base(original, 5))
    estructura = leer_estructura(ruta)
    assert len(estructura.registros) == 3 + 3 * 5


@pytest.mark.parametrize("n", [0, -1, heavy.HEAVY_MAX_PER_SIGNATURE + 1, 60_000])
def test_rechaza_tamanos_fuera_de_rango(original, n):
    with pytest.raises(ValueError, match="rango"):
        heavy.build_heavy_base(original, n)


def test_el_techo_es_menor_que_el_tamano_en_que_cayo_el_motor():
    assert heavy.HEAVY_PER_SIGNATURE <= heavy.HEAVY_MAX_PER_SIGNATURE < 60_000


def test_rechaza_una_base_que_no_es_la_del_catalogo(original):
    alterada = bytearray(original)
    alterada[-1] ^= 1
    with pytest.raises(ValueError, match="base"):
        heavy.build_heavy_base(bytes(alterada), 5)
    with pytest.raises(ValueError, match="base"):
        heavy.build_heavy_base(original + b"\0", 5)
