"""Especificación de contraste para una colección nueva de listas niveladas.

Se obtiene la expectativa del orden activo, antes de pedir la aprobación. No
lanza el motor, no importa Mopy y no busca ningún ESP de salida. Construye en
memoria la estructura que espera el comparador existente del producto.
"""

from __future__ import annotations

import hashlib
import json
import struct
import zlib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from sky_claw.local.mo2.wb315_lectura import Elemento, Forma, Lectura, Version
from sky_claw.local.tools.plugin_semantic_compare import EstructuraPlugin
from sky_claw.local.validators.plugin_limits import FULL_PLUGIN_LIMIT

_GRUPOS = (b"LVLN", b"LVLI", b"LVSP")


@dataclass(frozen=True, slots=True)
class _Cambio:
    origen: Version
    entradas: tuple[Elemento, ...]
    opciones: int
    global_: Forma | None
    modelo: bytes | None
    azar: int


def _por_objeto(v: Version) -> dict[Forma, list[Elemento]]:
    por_objeto: dict[Forma, list[Elemento]] = {}
    for fila in v.entradas:
        por_objeto.setdefault(fila.objeto, []).append(fila)
    return por_objeto


def _cambio(versiones: list[Version]) -> _Cambio | None:
    base, final = versiones[0], versiones[-1]
    if any(v.condicion or v.editor != base.editor or v.limites != base.limites for v in versiones):
        raise ValueError("lista con condiciones o identidad variable no admitida")
    # Cada objeto es una unidad de decisión. Una baja se conserva como grupo
    # vacío. Sólo Relev puede volver a poblar el grupo con otras cantidades.
    por_plugin: dict[str, set[Forma]] = {}
    por_id: dict[Forma, list[Elemento]] = {}
    opciones = 0
    variable: Forma | None = None
    modelo: bytes | None = None
    for v in versiones:
        filas = _por_objeto(v)
        revisa = bool(filas) and "Relev" in v.etiquetas
        if "Delev" in v.etiquetas:
            for padre in v.padres:
                if padre in por_plugin:
                    for omitido in por_plugin[padre] - filas.keys():
                        por_id[omitido] = []
        for obj, grupo in filas.items():
            if revisa or obj not in por_id:
                por_id[obj] = grupo
        if sum(map(len, por_id.values())) > 255:
            raise ValueError("el motor tendría que truncar la lista")
        por_plugin[v.plugin.lower()] = set(filas)
        opciones = v.opciones if revisa else opciones | v.opciones
        if revisa or v.variable is not None:
            variable = v.variable
        if revisa or v.modelo is not None:
            modelo = v.modelo
    resultado = tuple(f for conjunto in por_id.values() for f in conjunto)
    if (opciones, variable, modelo) == (final.opciones, final.variable, final.modelo) and Counter(resultado) == Counter(
        final.entradas
    ):
        return None
    if not resultado:
        raise ValueError("lista vacía sin referencia aprobada")
    return _Cambio(base, resultado, opciones, variable, modelo, final.azar)


def _campo(clave: bytes, contenido: bytes) -> bytes:
    return struct.pack("<4sH", clave, len(contenido)) + contenido


def _identificador(objeto: Forma, indices: dict[str, int]) -> int:
    return (indices[objeto.origen] << 24) | objeto.local


def _cuerpo(c: _Cambio, indices: dict[str, int]) -> bytes:
    # El lector de Sky-Claw conserva profundidad, identidad del grupo, flags
    # y versión. Omite los sellos de tiempo y la descripción libre del TES4.
    propiedades = dict(EDID=c.origen.editor, OBND=c.origen.limites, LVLD=bytes([c.azar]), LVLF=bytes([c.opciones]))
    if c.global_ is not None:
        propiedades["LVLG"] = struct.pack("<I", _identificador(c.global_, indices))
    propiedades["LLCT"] = bytes([len(c.entradas)])
    campos = [_campo(k.encode("ascii"), v) for k, v in propiedades.items()]
    filas = sorted(c.entradas, key=lambda e: (e.nivel, _identificador(e.objeto, indices), e.cantidad))
    for entrada in filas:
        objeto = _identificador(entrada.objeto, indices)
        valor = struct.pack(
            "<H2sIH2s", entrada.nivel, entrada.auxiliar_nivel, objeto, entrada.cantidad, entrada.auxiliar_cantidad
        )
        campos.append(_campo(b"LVLO", valor))
    if c.modelo is not None:
        campos.append(_campo(b"MODL", c.modelo))
    contenido = b"".join(campos)
    flags = 0
    if c.origen.comprimida:
        flags = 0x40000
        contenido = struct.pack("<I", len(contenido)) + zlib.compress(contenido, level=6)
    return struct.pack("<B4sIIHH", 1, c.origen.tipo, 0, flags, 44, c.origen.revision) + contenido


def _maestros(cambios: dict[Forma, _Cambio], activos: tuple[str, ...]) -> tuple[str, ...]:
    usados = {forma.origen for forma in cambios}
    usados.add("skyrim.esm")
    for c in cambios.values():
        usados.update(e.objeto.origen for e in c.entradas)
        if c.global_ is not None:
            usados.add(c.global_.origen)
    maestros = tuple(n for n in activos if n.lower() in usados)
    if len(maestros) > FULL_PLUGIN_LIMIT or len(maestros) != len(usados):
        raise ValueError("maestros del parche fuera de alcance")
    return maestros


def prevision(lectura: Lectura, activos: tuple[str, ...], declaracion: Path) -> EstructuraPlugin:
    """La ruta identifica la declaración de procedencia, no un ESP escrito por Sky-Claw."""
    if not lectura.fuentes:
        raise ValueError("el perfil no tiene fuentes de listas niveladas")
    cambios: dict[Forma, _Cambio] = {}
    for clave, versiones in lectura.historial.items():
        if len(versiones) > 1:
            valor = _cambio(versiones)
            if valor is not None:
                cambios[clave] = valor
    if not cambios:
        raise ValueError("no hay diferencias de listas que justifiquen un parche")
    maestros = _maestros(cambios, activos)
    indices = {m.lower(): i for i, m in enumerate(maestros)}
    presentes = {c.origen.tipo for c in cambios.values()}
    grupos = tuple("0:" + (tipo + bytes(4)).hex() for tipo in _GRUPOS if tipo in presentes)
    registros: dict[tuple[str, int], tuple[bytes, ...]] = {
        (c.origen.tipo.decode("ascii"), _identificador(forma, indices)): (_cuerpo(c, indices),)
        for forma, c in cambios.items()
    }
    campos = [(b"HEDR", struct.pack("<fII", 1.71, len(registros) + len(grupos), 2048)), (b"CNAM", b"BASHED PATCH\0")]
    for m in maestros:
        campos.extend(((b"MAST", m.encode("cp1252") + b"\0"), (b"DATA", bytes(8))))
    return EstructuraPlugin(declaracion, maestros, 0x200, 44, tuple(campos), grupos, registros)


def huella(estructura: EstructuraPlugin) -> str:
    """Sella los mismos campos y multiplicidades que compara comparar_plugins."""
    sello = {
        "metodo": "wb315-ll-entradas-v1",
        "maestros": estructura.masters,
        "flags": estructura.flags,
        "version": estructura.form_version,
        "tes4": [(k.hex(), v.hex()) for k, v in estructura.header_sin_snam],
        "grupos": estructura.grupos,
        "registros": [(k, [s.hex() for s in v]) for k, v in sorted(estructura.registros.items())],
    }
    return hashlib.sha256(json.dumps(sello, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()
