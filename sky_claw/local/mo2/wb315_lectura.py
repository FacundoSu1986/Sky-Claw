"""Lectura acotada de las listas de Skyrim SE en los ganadores de MO2.

Sólo se abren las entradas activas de la vista. La identidad de una forma es el
plugin que la define y su número local. El byte alto se refiere al TES4 del
archivo que se está leyendo, no a la posición global en plugins.txt.
"""

from __future__ import annotations

import hashlib
import os
import re
import struct
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import BinaryIO

from sky_claw.local.mo2.wb315_lista_ampliada import PRIMARIOS
from sky_claw.local.mo2.wb315_vista import Entrada
from sky_claw.local.mo2.wrye_bash_contract import _path
from sky_claw.local.validators.plugin_header import PluginHeaderError, Tes4Record, read_tes4_record
from sky_claw.local.validators.plugin_limits import FULL_PLUGIN_LIMIT, LIGHT_PLUGIN_LIMIT

_TIPOS = {b"LVLI", b"LVLN", b"LVSP"}
_MAX_LISTA = 1024 * 1024
_MAX_VERSIONES = 200_000
_MAX_ENTRADAS = 1_000_000
_TAGS = ("Delev", "Relev")


@dataclass(frozen=True, slots=True)
class Forma:
    origen: str
    local: int


@dataclass(frozen=True, slots=True)
class Elemento:
    nivel: int
    objeto: Forma
    cantidad: int
    # WB conserva ambos segmentos al escribir LVLO. Sólo compara nivel, objeto y cantidad al fusionar.
    auxiliar_nivel: bytes = field(compare=False)
    auxiliar_cantidad: bytes = field(compare=False)


@dataclass(frozen=True, slots=True)
class Version:
    plugin: str
    padres: frozenset[str]
    etiquetas: frozenset[str]
    tipo: bytes
    editor: bytes
    limites: bytes
    azar: int
    opciones: int
    variable: Forma | None
    modelo: bytes | None
    entradas: tuple[Elemento, ...]
    condicion: bool
    revision: int
    comprimida: bool


@dataclass(frozen=True)
class Lectura:
    historial: dict[Forma, list[Version]]
    fuentes: list[dict[str, object]]


def _etiquetas(cabecera: Tes4Record) -> frozenset[str]:
    descripciones = [v for k, v in cabecera.subrecords if k == b"SNAM"]
    if len(descripciones) > 1:
        raise ValueError("descripción TES4 ambigua")
    if not descripciones:
        return frozenset()
    nota = descripciones[0].decode("cp1252", errors="replace").rstrip("\0")
    marcas = re.findall(r"\{\{\s*BASH\b", nota, re.IGNORECASE)
    if not marcas:
        return frozenset()
    coincidencia = re.search(r"\{\{BASH:([^{}]+)\}\}", nota, re.IGNORECASE)
    if len(marcas) != 1 or not coincidencia:
        raise ValueError("declaración BASH ambigua o incompleta")
    tags = [s.strip() for s in coincidencia[1].split(",")]
    if not all(tags) or len(tags) != len({s.lower() for s in tags}):
        raise ValueError("etiquetas vacías o repetidas")
    for nombre in tags:
        if nombre not in _TAGS and re.search("delev|relev", nombre, re.IGNORECASE):
            raise ValueError("etiqueta de nivelación no canónica")
    return frozenset(t for t in tags if t in _TAGS)


def _forma(numero: int, propietarios: tuple[str, ...]) -> Forma:
    indice = numero >> 24
    if indice >= len(propietarios) or numero == 0:
        raise ValueError("identificador sin origen declarado")
    return Forma(propietarios[indice], numero & 0xFFFFFF)


def _descomprimir(datos: bytes) -> bytes:
    largo = int.from_bytes(datos[:4], "little")
    if not 0 < largo <= _MAX_LISTA:
        raise ValueError("longitud de lista comprimida no admitida")
    flujo = zlib.decompressobj()
    try:
        bruto = flujo.decompress(datos[4:], largo + 1)
    except zlib.error as exc:
        raise ValueError("compresión de lista inválida") from exc
    if len(bruto) != largo or not flujo.eof or flujo.unused_data or flujo.unconsumed_tail:
        raise ValueError("longitud comprimida distinta del contenido")
    return bruto


@dataclass(frozen=True)
class _Archivo:
    nombre: str
    propietarios: tuple[str, ...]
    padres: frozenset[str]
    tags: frozenset[str]


def _lista(datos: bytes, archivo: _Archivo, tipo: bytes, revision: int, comprimida: bool) -> Version:
    campos: dict[bytes, bytes] = {}
    entradas: list[Elemento] = []
    condicion = False
    ultimo = b""
    pos = 0
    while pos < len(datos):
        if len(datos) - pos < 6:
            raise ValueError("campo truncado en una lista")
        clave, largo = struct.unpack_from("<4sH", datos, pos)
        pos += 6
        valor = datos[pos : pos + largo]
        pos += largo
        if len(valor) != largo or clave in campos:
            raise ValueError("campo truncado o duplicado")
        if clave == b"LVLO":
            if largo != 12 or b"LLCT" not in campos or len(entradas) >= 255:
                raise ValueError("entrada de lista fuera del contrato")
            nivel, aux_nivel, ref, cantidad, aux_cantidad = struct.unpack("<H2sIH2s", valor)
            entradas.append(Elemento(nivel, _forma(ref, archivo.propietarios), cantidad, aux_nivel, aux_cantidad))
        elif clave == b"COED":
            if ultimo != b"LVLO" or largo != 12 or tipo == b"LVSP":
                raise ValueError("condición de lista sin entrada")
            condicion = True
        elif clave in {b"EDID", b"OBND", b"LVLD", b"LVLF", b"LVLG", b"LLCT", b"MODL", b"MODT"}:
            campos[clave] = valor
        else:
            raise ValueError("campo de lista sin interpretación acreditada")
        ultimo = clave
    if (
        any(len(campos.get(k, b"")) != n for k, n in ((b"OBND", 12), (b"LVLD", 1), (b"LVLF", 1)))
        or campos.get(b"LLCT", b"\0") != bytes([len(entradas)])
        or not campos.get(b"EDID", b"").endswith(b"\0")
        or b"\0" in campos[b"EDID"][:-1]
        or not campos[b"EDID"][:-1]
        or (b"LVLG" in campos and (tipo == b"LVSP" or len(campos[b"LVLG"]) != 4))
        or (b"MODL" in campos and (tipo != b"LVLN" or not campos[b"MODL"].endswith(b"\0")))
        or (b"MODT" in campos and b"MODL" not in campos)
    ):
        raise ValueError("campos de lista incompletos o incoherentes")
    global_id = int.from_bytes(campos.get(b"LVLG", b""), "little")
    return Version(
        archivo.nombre,
        archivo.padres,
        archivo.tags,
        tipo,
        campos[b"EDID"],
        campos[b"OBND"],
        campos[b"LVLD"][0],
        campos[b"LVLF"][0],
        _forma(global_id, archivo.propietarios) if global_id else None,
        campos.get(b"MODL"),
        tuple(entradas),
        condicion,
        revision,
        comprimida,
    )


def _grupo(f: BinaryIO, fin: int, tipo: bytes, archivo: _Archivo) -> Iterator[tuple[Forma, Version]]:
    while f.tell() < fin:
        cabecera = f.read(24)
        if len(cabecera) != 24:
            raise ValueError("registro de lista truncado")
        firma, largo, flags, forma, _, version, revision = struct.unpack("<4sIIIIHH", cabecera)
        if (
            firma != tipo
            or f.tell() + largo > fin
            or flags not in (0, 0x40000)
            or not 0 < largo <= _MAX_LISTA
            or version > 44
        ):
            raise ValueError("tipo, tamaño, versión o flags de lista no admitidos")
        datos = f.read(largo)
        if len(datos) != largo:
            raise ValueError("registro incompleto")
        if flags:
            datos = _descomprimir(datos)
        yield _forma(forma, archivo.propietarios), _lista(datos, archivo, tipo, revision, bool(flags))


def _registros(f: BinaryIO, largo: int, archivo: _Archivo) -> Iterator[tuple[Forma, Version]]:
    grupos: set[bytes] = set()
    while f.tell() < largo:
        cabecera = f.read(24)
        if len(cabecera) != 24:
            raise ValueError("cabecera de grupo truncada")
        firma, tamano, tipo, clase = struct.unpack_from("<4sI4sI", cabecera)
        fin = f.tell() - 24 + tamano
        if firma != b"GRUP" or clase != 0 or tamano < 24 or fin > largo:
            raise ValueError("grupo superior de plugin inválido")
        if tipo in _TIPOS:
            if tipo in grupos:
                raise ValueError("grupo de listas repetido")
            grupos.add(tipo)
            yield from _grupo(f, fin, tipo, archivo)
        else:
            f.seek(fin)


def _archivo(nombre: str, registro: Tes4Record, anteriores: set[str]) -> _Archivo:
    maestros = tuple(m.lower() for m in registro.masters)
    if (
        not registro.subrecords
        or registro.subrecords[0][0] != b"HEDR"
        or len(registro.subrecords[0][1]) != 12
        or len(maestros) > FULL_PLUGIN_LIMIT
        or len(set(maestros)) != len(maestros)
        or not set(maestros) <= anteriores
    ):
        raise ValueError("cabecera o dependencia ausente, repetida o posterior")
    return _Archivo(nombre, (*maestros, nombre.lower()), frozenset(maestros), _etiquetas(registro))


def leer(activos: tuple[str, ...], vista: dict[str, Entrada]) -> Lectura:
    """Lee sólo ganadores activos y vuelve a verificar los hashes sobre los mismos descriptores."""
    vistos: set[str] = set()
    historial: dict[Forma, list[Version]] = {}
    fuentes: list[dict[str, object]] = []
    ligeros = versiones = elementos = 0
    for nombre in activos:
        clave = nombre.lower()
        ganador = vista.get(clave)
        if clave in vistos or not ganador or ganador.ruta.lower() != clave or ganador.archivo.name.lower() != clave:
            raise ValueError("plugin activo ausente, ambiguo o de otra ruta")
        with _path(ganador.archivo).open("rb") as f:
            inicio = os.fstat(f.fileno())
            try:
                cabecera = read_tes4_record(f, nombre)
            except PluginHeaderError as exc:
                raise ValueError("cabecera de plugin incompleta") from exc
            archivo = _archivo(nombre, cabecera, vistos)
            ligeros += int(clave.endswith(".esl") or bool(cabecera.flags & 0x200))
            vistos.add(clave)
            if ligeros > LIGHT_PLUGIN_LIMIT or len(vistos) - ligeros > FULL_PLUGIN_LIMIT:
                raise ValueError("el orden activo supera los slots de Skyrim SE")
            modifica = False
            for forma, fila in _registros(f, inicio.st_size, archivo):
                registros = historial.setdefault(forma, [])
                if registros:
                    if registros[-1].plugin == nombre or registros[0].tipo != fila.tipo:
                        raise ValueError("forma repetida o con tipo contradictorio")
                    modifica = True
                elif forma.origen != clave:
                    raise ValueError("lista sin declaración original")
                registros.append(fila)
                versiones += 1
                elementos += len(fila.entradas)
                if versiones > _MAX_VERSIONES or elementos > _MAX_ENTRADAS:
                    raise ValueError("el análisis excede la capacidad admitida")
            if modifica and nombre not in PRIMARIOS:
                fuentes.append({"plugin": nombre, "tags": sorted(archivo.tags)})
            f.seek(0)
            identificador = hashlib.file_digest(f, "sha256").hexdigest()
            fin = os.fstat(f.fileno())
            if identificador != ganador.sha256 or (inicio.st_size, inicio.st_mtime_ns) != (
                fin.st_size,
                fin.st_mtime_ns,
            ):
                raise ValueError("cambió un plugin durante el análisis")
    return Lectura(historial, fuentes)
