# SPDX-License-Identifier: GPL-3.0-or-later
"""Lectura de tablas para Wrye Bash v315, 26-12-2026.

Sigue la selección de ModInfo.getStringsPaths y el formato de ABsa.extract_assets
del Wrye Bash Team. Usa sus índices de Skyrim SE y entrega flujos en memoria.
"""

from __future__ import annotations

import hashlib
import io
import os
import struct
from pathlib import Path

_MAX_TABLA = 64 * 1024 * 1024
_MAX_FILAS = 1_000_000


def _validar(datos: bytes, extension: str) -> None:
    if extension not in {".strings", ".dlstrings", ".ilstrings"} or not 8 <= len(datos) <= _MAX_TABLA:
        raise ValueError("Tabla de idioma inválida")
    cantidad, tam = struct.unpack_from("<II", datos)
    comienzo = 8 + cantidad * 8
    if comienzo + tam != len(datos) or cantidad > _MAX_FILAS or (cantidad == 0 and tam != 0):
        raise ValueError("Tamaño de tabla inesperado")
    vistos = set()
    ultimo_nulo = datos.rfind(b"\0", comienzo)
    for identificador, pos in struct.iter_unpack("<II", memoryview(datos)[8:comienzo]):
        if pos >= tam or identificador in vistos:
            raise ValueError("Índice de tabla inválido")
        vistos.add(identificador)
        if extension == ".strings":
            if comienzo + pos > ultimo_nulo:
                raise ValueError("Cadena sin terminar")
        else:
            if pos + 4 > tam:
                raise ValueError("Longitud incompleta")
            largo = struct.unpack_from("<I", datos, comienzo + pos)[0]
            fin = pos + 4 + largo
            if not largo or fin > tam or datos[comienzo + fin - 1]:
                raise ValueError("Texto localizado incompleto")


class Tabla(io.BytesIO):
    """Interfaz de lectura en memoria que usa StringTable de esta edición."""

    def __init__(self, nombre: str, datos: bytes):
        self.stail = nombre
        self.cext = Path(nombre).suffix.lower()
        _validar(datos, self.cext)
        self.sha256 = hashlib.sha256(datos).hexdigest()
        super().__init__(datos)


def _leer(stream, n: int) -> bytes:
    if not 0 <= n <= _MAX_TABLA:
        raise ValueError("Tamaño de recurso inválido")
    raw = stream.read(n)
    if len(raw) != n:
        raise ValueError("Recurso truncado")
    return raw


def _registro(stream, header, record) -> bytes:
    tam = record.raw_data_size()
    stream.seek(record.raw_file_data_offset)
    if header.embed_filenames():
        n = _leer(stream, 1)[0]
        _leer(stream, n)
        tam -= n + 1
    if bool(header.is_compressed()) == bool(record.compression_toggle()):
        return _leer(stream, tam)

    from lz4.frame import LZ4FrameDecompressor

    esperado = struct.unpack("<I", _leer(stream, 4))[0]
    if not 8 <= esperado <= _MAX_TABLA:
        raise ValueError("Tamaño de tabla comprimida inválido")
    with LZ4FrameDecompressor() as lector:
        datos = lector.decompress(_leer(stream, tam - 4), max_length=esperado + 1)
        if not lector.eof or lector.unused_data or len(datos) != esperado:
            raise ValueError("Recurso LZ4 no coincide con su tamaño")
    return datos


def _tablas(bsa, rutas):
    bsa._load_bsa()
    try:
        filas = bsa._map_assets_to_folders(bsa._map_files_to_folders(rutas))
    finally:
        bsa.bsa_folders.clear()
    faltan = {ruta.lower() for ruta in rutas}
    with open(bsa.abs_path, "rb") as archivo:
        for carpeta, registros in filas.items():
            for nombre, registro in registros:
                clave = os.path.join(carpeta, nombre).lower()
                if clave not in faltan:
                    raise ValueError("Índice BSA ambiguo")
                faltan.remove(clave)
                yield clave, Tabla(nombre, _registro(archivo, bsa.bsa_header, registro))
    if faltan:
        raise ValueError("Índice BSA incompleto")


def seleccionar(hojas, sueltas, archivos, orden, evidencia):
    """Primero los archivos sueltos, después el orden efectivo de BSA de WB."""
    hojas = tuple(hojas)
    tablas = {}
    faltan = set()
    for hoja in hojas:
        ruta = sueltas.get(hoja.lower())
        if ruta is None:
            faltan.add(hoja)
        else:
            with open(ruta, "rb") as stream:
                tabla = Tabla(Path(hoja).name, stream.read(_MAX_TABLA + 1))
            tablas[hoja.lower()] = (tabla, "loose")
    prioridad = sorted((a for a in archivos if a in orden), key=orden.__getitem__, reverse=True)
    prioridad.extend(a for a in archivos if a not in orden)
    for bsa in prioridad:
        if not faltan:
            break
        incluidos = bsa.has_assets(faltan)
        if incluidos:
            for clave, tabla in _tablas(bsa, incluidos):
                tablas[clave] = (tabla, str(bsa.fn_key))
            faltan.difference_update(incluidos)
    if faltan:
        raise ValueError("Faltan tablas de idioma")
    for clave, (tabla, fuente) in tablas.items():
        fila = {"source": fuente, "sha256": tabla.sha256}
        if evidencia.setdefault(clave.replace("\\", "/"), fila) != fila:
            raise ValueError("La selección de tablas cambió")
    return tuple(tablas[hoja.lower()][0] for hoja in hojas)
