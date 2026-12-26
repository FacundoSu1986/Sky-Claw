"""Lectura independiente de listas desde el orden activo de la vista de MO2."""

from __future__ import annotations

import hashlib
import struct
import zlib
from pathlib import Path

import pytest

from sky_claw.local.mo2.wb315_vista import Entrada


def campo(tipo: bytes, datos: bytes) -> bytes:
    return struct.pack("<4sH", tipo, len(datos)) + datos


def registro(tipo: bytes, datos: bytes, id_forma: int = 0, flags: int = 0, ultimo: int = 0) -> bytes:
    return struct.pack("<4sIIIIHH", tipo, len(datos), flags, id_forma, 0, 44, ultimo) + datos


def grupo(tipo: bytes, datos: bytes) -> bytes:
    return struct.pack("<4sI4sIII", b"GRUP", 24 + len(datos), tipo, 0, 0, 0) + datos


def campos(
    objetos: tuple[tuple[int, int, int], ...],
    *,
    flags: int = 1,
    azar: int = 0,
    extra: bytes = b"",
    nombre: bytes = b"Valor",
) -> bytes:
    cabecera = b"".join(
        [
            campo(b"EDID", nombre + b"\0"),
            campo(b"OBND", bytes(12)),
            campo(b"LVLD", bytes([azar])),
            campo(b"LVLF", bytes([flags])),
            extra,
            campo(b"LLCT", bytes([len(objetos)])),
        ]
    )
    return cabecera + b"".join(
        campo(b"LVLO", struct.pack("<H2xIH2x", nivel, forma, cantidad)) for nivel, forma, cantidad in objetos
    )


def plugin(cuerpo: bytes = b"", padres: tuple[str, ...] = (), nota: bytes = b"", flags: int = 0) -> bytes:
    titulo = campo(b"HEDR", struct.pack("<fII", 1.71, 2, 2048))
    if nota:
        titulo += campo(b"SNAM", nota + b"\0")
    for padre in padres:
        titulo += campo(b"MAST", padre.encode("cp1252") + b"\0") + campo(b"DATA", bytes(8))
    return registro(b"TES4", titulo, flags=flags) + cuerpo


def vista(d: Path, datos: dict[str, bytes]) -> dict[str, Entrada]:
    d.mkdir(parents=True, exist_ok=True)
    salida = {}
    for nombre, bruto in datos.items():
        archivo = d / nombre
        archivo.write_bytes(bruto)
        salida[nombre.lower()] = Entrada(archivo, nombre, hashlib.sha256(bruto).hexdigest())
    return salida


@pytest.mark.parametrize("tipo", [b"LVLI", b"LVLN", b"LVSP"])
def test_lee_la_vista_y_mapea_formas_por_maestro_no_por_posicion(tmp_path: Path, tipo: bytes) -> None:
    from sky_claw.local.mo2.wb315_lectura import Forma, leer

    datos = campos(((3, 0x01000ABC, 1), (7, 0x00000DEF, 5)))
    comprimido = struct.pack("<I", len(datos)) + zlib.compress(datos)
    textos = {
        "Skyrim.esm": plugin(grupo(b"MISC", b"relleno") + grupo(tipo, registro(tipo, campos(()), 0x801))),
        "Base.esl": plugin(flags=0x200),
        "Sur.esp": plugin(
            grupo(tipo, registro(tipo, comprimido, 0x01000801, 0x40000)),
            ("Base.esl", "Skyrim.esm"),
            b"descripcion {{BASH:Invent, Relev, Delev}}",
        ),
    }
    archivos = vista(tmp_path, {**textos, "Inactivo.esp": b"roto"})
    lectura = leer(tuple(textos), archivos)
    assert lectura.fuentes == [{"plugin": "Sur.esp", "tags": ["Delev", "Relev"]}]
    clave = Forma("skyrim.esm", 0x801)
    assert list(lectura.historial) == [clave]
    primera, otra = lectura.historial[clave]
    assert primera.plugin == "Skyrim.esm"
    assert otra.tipo == tipo
    assert [f.objeto for f in otra.entradas] == [Forma("skyrim.esm", 0xABC), Forma("base.esl", 0xDEF)]
    assert [f.nivel for f in otra.entradas] == [3, 7]
    assert [f.cantidad for f in otra.entradas] == [1, 5]


def test_solo_deriva_etiquetas_de_cabeceras_activas_y_omite_altas_sin_conflicto(tmp_path: Path) -> None:
    from sky_claw.local.mo2.wb315_lectura import leer

    def cuerpo(i: int) -> bytes:
        return grupo(b"LVLI", registro(b"LVLI", campos(((1, 15, 1),)), i))

    datos = {
        "Skyrim.esm": plugin(cuerpo(201)),
        "Isla.esp": plugin(cuerpo(555), nota=b"Sin tags"),
        "Sur.esp": plugin(cuerpo(201), ("Skyrim.esm",), b"{{BASH:Names}}"),
    }
    archivos = vista(tmp_path, datos)
    assert leer(tuple(datos), archivos).fuentes == [{"plugin": "Sur.esp", "tags": []}]


@pytest.mark.parametrize(
    "problema",
    [
        "ausente",
        "hash",
        "nombre",
        "cambio",
        "repetido",
        "maestro_ausente",
        "padre_despues",
        "orden_duplicado",
        "cabecera",
    ],
)
def test_no_acepta_un_plugin_distinto_del_aprobado(tmp_path: Path, problema: str) -> None:
    from sky_claw.local.mo2.wb315_lectura import leer

    padres = ("Skyrim.esm",)
    if problema == "maestro_ausente":
        padres = ("Falta.esm",)
    if problema == "repetido":
        padres *= 2
    datos = {"Skyrim.esm": plugin(), "Sur.esp": plugin(padres=padres) if problema != "cabecera" else b"TES4"}
    orden = tuple(datos)
    archivos = vista(tmp_path, datos)
    f = archivos["sur.esp"]
    if problema == "ausente":
        del archivos["sur.esp"]
    if problema == "hash":
        archivos["sur.esp"] = Entrada(f.archivo, f.ruta, "0" * 64)
    if problema == "nombre":
        archivos["sur.esp"] = Entrada(f.archivo, "Otro.esp", f.sha256)
    if problema == "cambio":
        f.archivo.write_bytes(plugin(nota=b"distinto"))
    if problema == "padre_despues":
        orden = orden[::-1]
    if problema == "orden_duplicado":
        orden += ("sur.esp",)
    with pytest.raises(ValueError):
        leer(orden, archivos)


@pytest.mark.parametrize(
    "nota",
    [
        b"{{BASH:Delev",
        b"{{BASH:Delev,Delev}}",
        b"{{BASH:relev}}",
        b"{{BASH:Delev}}{{BASH:Relev}}",
        b"{{BASH:Delev,,Names}}",
    ],
)
def test_no_hay_inferencia_parcial_de_tags(tmp_path: Path, nota: bytes) -> None:
    from sky_claw.local.mo2.wb315_lectura import leer

    with pytest.raises(ValueError):
        leer(("Norte.esp",), vista(tmp_path, {"Norte.esp": plugin(nota=nota)}))


_BASE = campos(((1, 10, 1),))
_UNO = registro(b"LVLI", _BASE, 12)


@pytest.mark.parametrize(
    ("cuerpo", "padres"),
    [
        (b"GRUP", ()),
        (grupo(b"LVLI", _UNO)[:-1], ()),
        (grupo(b"LVLI", b"LVLI"), ()),
        (grupo(b"LVLI", _UNO + _UNO), ()),
        (grupo(b"LVLN", _UNO), ()),
        (grupo(b"LVLI", registro(b"LVLI", _BASE, 12, 0x20)), ()),
        (grupo(b"LVLI", registro(b"LVLI", _BASE, 0x02000001)), ()),
        (grupo(b"LVLI", registro(b"LVLI", campos(((1, 0x01000002, 1),)), 12)), ()),
        (grupo(b"LVLI", registro(b"LVLI", _BASE + b"?", 12)), ()),
        (grupo(b"LVLI", registro(b"LVLI", _BASE + campo(b"LLCT", b"\x01"), 12)), ()),
        (grupo(b"LVLI", registro(b"LVLI", _BASE.replace(b"LLCT\x01\0\x01", b"LLCT\x01\0\x02"), 12)), ()),
        (grupo(b"LVLI", registro(b"LVLI", _BASE + campo(b"XTRA", b"X"), 12)), ()),
        (grupo(b"LVLI", registro(b"LVLI", b"bad", 12, 0x40000)), ()),
        (grupo(b"LVLI", registro(b"LVLI", struct.pack("<I", 3) + zlib.compress(_BASE), 12, 0x40000)), ()),
        (
            grupo(b"LVLI", registro(b"LVLI", struct.pack("<I", len(_BASE)) + zlib.compress(_BASE) + b"?", 12, 0x40000)),
            (),
        ),
        (grupo(b"LVLI", registro(b"LVLI", _BASE, 22)), ("Skyrim.esm",)),
        (grupo(b"LVLI", _UNO) + grupo(b"LVLI", registro(b"LVLI", _BASE, 102)), ()),
    ],
)
def test_no_omite_una_lista_danada_o_ajena(tmp_path: Path, cuerpo: bytes, padres: tuple[str, ...]) -> None:
    from sky_claw.local.mo2.wb315_lectura import leer

    datos = {"Skyrim.esm": plugin(), "Sur.esp": plugin(cuerpo, padres)}
    with pytest.raises(ValueError):
        leer(tuple(datos), vista(tmp_path, datos))


def test_distingue_el_limite_full_del_light(tmp_path: Path) -> None:
    from sky_claw.local.mo2.wb315_lectura import leer

    activos = {f"M{i}.esp": plugin() for i in range(254)}
    activos["Ligero.esp"] = plugin(flags=0x200)
    a = vista(tmp_path, activos)
    assert leer(tuple(activos), a).fuentes == []
    sin_light = vista(tmp_path / "full", {"Ligero.esp": plugin()})
    with pytest.raises(ValueError):
        leer(tuple(activos), {**a, **sin_light})
