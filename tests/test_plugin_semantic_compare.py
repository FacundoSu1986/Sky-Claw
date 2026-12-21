"""Tests del comparador semántico TES4 (MIT)."""

from __future__ import annotations

import pathlib
import struct

from sky_claw.local.tools.plugin_semantic_compare import comparar_plugins, leer_estructura


def _tes4(*, snam: bytes = b"t1", masters=("Skyrim.esm",), records=((b"LVLI", 1, b"DATA"),)) -> bytes:
    data = b"HEDR" + struct.pack("<H", 12) + struct.pack("<fII", 1.71, len(records), 0x800)
    data += b"CNAM" + struct.pack("<H", len(b"PATCH") + 1) + b"PATCH\x00"
    data += b"SNAM" + struct.pack("<H", len(snam)) + snam
    for m in masters:
        raw = m.encode() + b"\x00"
        data += b"MAST" + struct.pack("<H", len(raw)) + raw
        data += b"DATA" + struct.pack("<H", 8) + struct.pack("<Q", 1000)
    grupos = b""
    for sig, fid, payload in records:
        rec = sig + struct.pack("<I", len(payload)) + b"\x00" * 4 + struct.pack("<I", fid) + b"\x00" * 8 + payload
        grupos += b"GRUP" + struct.pack("<I", 24 + len(rec)) + sig + b"\x00" * 12 + rec
    return b"TES4" + struct.pack("<I", len(data)) + b"\x00" * 16 + data + grupos


def _write(tmp_path: pathlib.Path, name: str, data: bytes) -> pathlib.Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_plugins_identicos_son_equivalentes(tmp_path: pathlib.Path) -> None:
    a = _write(tmp_path, "a.esp", _tes4())
    b = _write(tmp_path, "b.esp", _tes4())

    resultado = comparar_plugins(leer_estructura(a), leer_estructura(b))

    assert resultado.equivalentes is True
    assert resultado.diferencias == ()


def test_snam_distinto_no_rompe_equivalencia(tmp_path: pathlib.Path) -> None:
    a = _write(tmp_path, "a.esp", _tes4(snam=b"2026-11-07T20:00:00"))
    b = _write(tmp_path, "b.esp", _tes4(snam=b"2026-11-07T21:00:00"))

    resultado = comparar_plugins(leer_estructura(a), leer_estructura(b))

    assert resultado.equivalentes is True


def test_snam_extendido_no_rompe_equivalencia(tmp_path: pathlib.Path) -> None:
    normal = _tes4(snam=b"x")
    inicio = normal.index(b"SNAM")
    largo = b"x" * 65536
    extendido = b"XXXX" + struct.pack("<HI", 4, len(largo)) + b"SNAM\x00\x00" + largo
    variante = bytearray(normal[:inicio] + extendido + normal[inicio + 7 :])
    struct.pack_into("<I", variante, 4, struct.unpack_from("<I", normal, 4)[0] + len(extendido) - 7)
    a = _write(tmp_path, "normal.esp", normal)
    b = _write(tmp_path, "extendido.esp", variante)

    assert comparar_plugins(leer_estructura(a), leer_estructura(b)).equivalentes is True


def test_payload_distinto_se_reporta(tmp_path: pathlib.Path) -> None:
    a = _write(tmp_path, "a.esp", _tes4(records=((b"LVLI", 1, b"DATA-A"),)))
    b = _write(tmp_path, "b.esp", _tes4(records=((b"LVLI", 1, b"DATA-B"),)))

    resultado = comparar_plugins(leer_estructura(a), leer_estructura(b))

    assert resultado.equivalentes is False
    assert resultado.registros_distintos == (("LVLI", 1),)


def test_registro_faltante_y_masters_distintos_se_reportan(tmp_path: pathlib.Path) -> None:
    a = _write(tmp_path, "a.esp", _tes4(records=((b"LVLI", 1, b"A"), (b"LVLI", 2, b"B"))))
    b = _write(tmp_path, "b.esp", _tes4(masters=("Skyrim.esm", "Dawnguard.esm"), records=((b"LVLI", 1, b"A"),)))

    resultado = comparar_plugins(leer_estructura(a), leer_estructura(b))

    assert resultado.equivalentes is False
    assert resultado.solo_en_a == (("LVLI", 2),)
    assert any("masters" in d for d in resultado.diferencias)


def test_bytes_sobrantes_son_rechazados(tmp_path: pathlib.Path) -> None:
    import pytest

    from sky_claw.local.tools.plugin_semantic_compare import PluginSemanticoError

    archivo = _write(tmp_path, "truncado.esp", _tes4() + b"RESTO")
    with pytest.raises(PluginSemanticoError):
        leer_estructura(archivo)


def test_flags_de_registro_distintos_no_son_equivalentes(tmp_path: pathlib.Path) -> None:
    original = _tes4()
    alterado = bytearray(original)
    registro = original.index(b"LVLI", original.index(b"GRUP") + 12)
    struct.pack_into("<I", alterado, registro + 8, 0x20)
    a = _write(tmp_path, "a.esp", original)
    b = _write(tmp_path, "b.esp", bytes(alterado))
    assert not comparar_plugins(leer_estructura(a), leer_estructura(b)).equivalentes


def test_jerarquia_de_grupos_distinta_no_se_confunde_con_el_mismo_preorden(tmp_path: pathlib.Path) -> None:
    original = _tes4()
    offset = original.index(b"GRUP")
    header, group = original[:offset], original[offset:]
    outer = b"GRUP" + struct.pack("<I", 24 + len(group)) + b"OTRO" + b"\x00" * 12
    empty = b"GRUP" + struct.pack("<I", 24) + b"OTRO" + b"\x00" * 12
    a = _write(tmp_path, "anidado.esp", header + outer + group)
    b = _write(tmp_path, "plano.esp", header + empty + group)
    assert not comparar_plugins(leer_estructura(a), leer_estructura(b)).equivalentes
