"""Comparador semántico de plugins TES4 para paridad GUI/sidecar (MIT).

No implementa merge ni interpreta leveled lists: compara estructura canónica
(masters, header sin SNAM, grupos y registros por firma+FormID) para que E3 no
dependa de una igualdad de sha256 que el timestamp vuelve imposible.
"""

from __future__ import annotations

import pathlib
import struct
from dataclasses import dataclass

from sky_claw.local.validators.plugin_header import PluginHeaderError, read_tes4_record

__all__ = ["ComparacionPlugins", "PluginSemanticoError", "comparar_plugins", "leer_estructura"]


class PluginSemanticoError(ValueError):
    """El archivo no es un TES4 legible para comparar."""


@dataclass(frozen=True)
class EstructuraPlugin:
    path: pathlib.Path
    masters: tuple[str, ...]
    flags: int
    form_version: int
    header_sin_snam: tuple[tuple[bytes, bytes], ...]
    grupos: tuple[str, ...]
    registros: dict[tuple[str, int], tuple[bytes, ...]]


@dataclass(frozen=True)
class ComparacionPlugins:
    equivalentes: bool
    diferencias: tuple[str, ...]
    solo_en_a: tuple[tuple[str, int], ...] = ()
    solo_en_b: tuple[tuple[str, int], ...] = ()
    registros_distintos: tuple[tuple[str, int], ...] = ()


def _walk(
    data: bytes,
    start: int,
    end: int,
    registros: dict[tuple[str, int], list[bytes]],
    grupos: list[str],
    depth: int = 0,
    ancestry: bytes = b"",
) -> None:
    if depth > 64:
        raise PluginSemanticoError("anidamiento GRUP excesivo")
    pos = start
    while pos + 24 <= end:
        sig = data[pos : pos + 4]
        size = struct.unpack_from("<I", data, pos + 4)[0]
        if sig == b"GRUP":
            if size < 24 or pos + size > end:
                raise PluginSemanticoError(f"GRUP inválido en offset {pos}")
            identity = data[pos + 8 : pos + 16]
            grupos.append(f"{depth}:{identity.hex()}")
            _walk(data, pos + 24, pos + size, registros, grupos, depth + 1, ancestry + identity)
            pos += size
        else:
            if pos + 24 + size > end:
                raise PluginSemanticoError(f"registro inválido en offset {pos}")
            form_id = struct.unpack_from("<I", data, pos + 12)[0]
            # Flags, versión y payload sí afectan semántica; timestamp/VCS no.
            payload = (
                bytes([depth])
                + ancestry
                + data[pos + 8 : pos + 12]
                + data[pos + 20 : pos + 24]
                + data[pos + 24 : pos + 24 + size]
            )
            registros.setdefault((sig.decode("latin1"), form_id), []).append(payload)
            pos += 24 + size
    if pos != end:
        raise PluginSemanticoError("bytes residuales o registro truncado")


def leer_estructura(ruta: pathlib.Path | str) -> EstructuraPlugin:
    path = pathlib.Path(ruta)
    try:
        with path.open("rb") as stream:
            tes4 = read_tes4_record(stream, path.name)
            if not tes4.subrecords:
                raise PluginSemanticoError(f"{path.name}: header TES4 vacío")
            data = stream.read()
    except PluginHeaderError as exc:
        raise PluginSemanticoError(str(exc)) from exc
    except OSError as exc:
        raise PluginSemanticoError(f"no se pudo leer {path}: {exc}") from exc
    header = tuple((sig, value) for sig, value in tes4.subrecords if sig != b"SNAM")
    registros: dict[tuple[str, int], list[bytes]] = {}
    grupos: list[str] = []
    _walk(data, 0, len(data), registros, grupos)
    return EstructuraPlugin(
        path=path,
        masters=tes4.masters,
        flags=tes4.flags,
        form_version=tes4.form_version,
        header_sin_snam=header,
        grupos=tuple(grupos),
        registros={k: tuple(sorted(v)) for k, v in registros.items()},
    )


def comparar_plugins(a: EstructuraPlugin, b: EstructuraPlugin) -> ComparacionPlugins:
    diferencias: list[str] = []
    if a.masters != b.masters:
        diferencias.append(f"masters: {a.masters!r} != {b.masters!r}")
    if a.flags != b.flags:
        diferencias.append(f"flags: 0x{a.flags:08X} != 0x{b.flags:08X}")
    if a.form_version != b.form_version:
        diferencias.append(f"form_version: {a.form_version} != {b.form_version}")
    if a.header_sin_snam != b.header_sin_snam:
        diferencias.append("header TES4 (sin SNAM) distinto")
    if a.grupos != b.grupos:
        diferencias.append(f"grupos: {a.grupos!r} != {b.grupos!r}")
    solo_a = tuple(sorted(set(a.registros) - set(b.registros)))
    solo_b = tuple(sorted(set(b.registros) - set(a.registros)))
    distintos = tuple(
        sorted(key for key in set(a.registros) & set(b.registros) if a.registros[key] != b.registros[key])
    )
    if solo_a:
        diferencias.append(f"{len(solo_a)} registros sólo en A")
    if solo_b:
        diferencias.append(f"{len(solo_b)} registros sólo en B")
    if distintos:
        diferencias.append(f"{len(distintos)} registros con payload distinto")
    return ComparacionPlugins(
        equivalentes=not diferencias,
        diferencias=tuple(diferencias),
        solo_en_a=solo_a,
        solo_en_b=solo_b,
        registros_distintos=distintos,
    )
