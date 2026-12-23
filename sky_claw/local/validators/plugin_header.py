"""Lectura del header TES4 de un plugin — parser binario canónico (T-17 seed).

Lee el record ``TES4`` (siempre el primero de un ``.esp``/``.esm``/``.esl``)
sin xEdit ni LOOT y sin cargar el archivo completo: solo el header (24 bytes +
``dataSize``). Devuelve lo que el preflight necesita saber ANTES de tocar nada
— los masters declarados y los flags reales del record (master/light).

Es la pieza compartida que consumen los sensores del preflight:
:mod:`missing_masters` (masters) y :mod:`plugin_limits` (pools full/light). Un
único parser evita divergencias; es el germen del ``PluginHeaderInspector`` de
T-17 (ESL real, versión de header 43/44, FormIDs).

Formato del record TES4 (Skyrim SE): ``TES4`` + ``dataSize`` (u32) + ``flags``
(u32) + ``formID`` (u32) + ``vc`` (u32) + ``formVersion`` (u16) + ``vc2``
(u16); luego subrecords ``firma(4) + size(u16) + data``. Cada master es un
``MAST`` (zstring cp1252). El record TES4 nunca está comprimido.
"""

from __future__ import annotations

import logging
import pathlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import BinaryIO

#: Extensiones de plugin que el juego carga. Vive acá —junto al parser— porque
#: los tres sensores que indexan plugins necesitan exactamente el mismo criterio.
PLUGIN_SUFFIXES: frozenset[str] = frozenset({".esp", ".esm", ".esl"})

#: Tamaño del header del record TES4 en Skyrim SE.
_TES4_HEADER_SIZE = 24

#: Límite defensivo para el payload del record TES4: los masters viven en el
#: header (pocos KiB); 1 MiB deja margen sin permitir lecturas abusivas ante un
#: ``dataSize`` corrupto o malicioso.
_MAX_TES4_DATA_SIZE = 1024 * 1024

#: Flags del record TES4 relevantes para clasificar el plugin.
_FLAG_MASTER = 0x00000001  # ESM: carga como master (afecta el rank de orden).
_FLAG_LIGHT = 0x00000200  # ESL/ESPFE: consume slot del pool ligero (FE), no full.


class PluginHeaderError(Exception):
    """El archivo no tiene un header TES4 legible (truncado o no es un plugin)."""


@dataclass(frozen=True, slots=True)
class PluginHeader:
    """Datos del header TES4 que el preflight necesita.

    Attributes:
        masters: Masters declarados (subrecords ``MAST``), en orden. Es una
            tupla para que el dataclass ``frozen`` sea inmutable y hasheable de
            verdad (review Copilot PR #250).
        is_master: Flag ESM (0x1) — carga como master.
        is_light: Flag light/ESL (0x200) — cuenta contra el pool ligero (FE),
            aunque la extensión sea ``.esp`` (caso ESPFE, muy común).
        form_version: Versión del formato del record (bytes 20-22 del header).
            Skyrim SE espera 44; 43 = plugin de LE sin portear (T-21).
    """

    masters: tuple[str, ...]
    is_master: bool
    is_light: bool
    form_version: int


@dataclass(frozen=True, slots=True)
class Tes4Record:
    """Campos del primer record leídos por el parser canónico."""

    flags: int
    form_version: int
    subrecords: tuple[tuple[bytes, bytes], ...]

    @property
    def masters(self) -> tuple[str, ...]:
        return tuple(
            field.rstrip(b"\x00").decode("cp1252", errors="replace") for sig, field in self.subrecords if sig == b"MAST"
        )


def read_tes4_record(stream: BinaryIO, name: str) -> Tes4Record:
    """Lee el record TES4 y deja el stream al comienzo del cuerpo."""
    head = stream.read(_TES4_HEADER_SIZE)
    if len(head) < _TES4_HEADER_SIZE or head[:4] != b"TES4":
        raise PluginHeaderError(f"{name}: no tiene un header TES4 válido.")
    data_size = int.from_bytes(head[4:8], "little")
    if data_size > _MAX_TES4_DATA_SIZE:
        raise PluginHeaderError(f"{name}: header TES4 demasiado grande ({data_size} bytes).")
    data = stream.read(data_size)
    if len(data) < data_size:
        raise PluginHeaderError(f"{name}: header TES4 truncado.")
    return Tes4Record(
        flags=int.from_bytes(head[8:12], "little"),
        form_version=int.from_bytes(head[20:22], "little"),
        subrecords=_parse_subrecords(name, data),
    )


def read_plugin_header(plugin: pathlib.Path) -> PluginHeader:
    """Lee los masters y flags sin abrir el cuerpo del plugin."""
    try:
        with plugin.open("rb") as fh:
            record = read_tes4_record(fh, plugin.name)
    except OSError as exc:
        raise PluginHeaderError(f"{plugin.name}: no se pudo leer ({exc}).") from exc

    return PluginHeader(
        masters=record.masters,
        is_master=bool(record.flags & _FLAG_MASTER),
        is_light=bool(record.flags & _FLAG_LIGHT),
        form_version=record.form_version,
    )


def index_plugin_files(
    plugin_dirs: Sequence[pathlib.Path],
    *,
    log: logging.Logger,
) -> dict[str, pathlib.Path]:
    """Nombre casefold → ruta del plugin (primer directorio gana).

    Fuera del VFS de MO2 los plugins están repartidos entre ``mods/<Mod>/``, el
    ``overwrite`` y el ``Data`` del juego, por eso se aceptan varios directorios
    y el orden importa: es la precedencia del VFS, y el primero que tenga el
    nombre gana. El casefold del nombre es lo que hace que el matching sea
    case-insensitive como en Windows.

    Un directorio o una entrada inaccesible degrada a best-effort (se loguea en
    ``log`` y se sigue): el preflight no puede tumbarse porque una carpeta de
    mods tenga permisos raros.

    Args:
        plugin_dirs: Directorios a indexar, en orden de precedencia. No se
            recorre recursivo: los plugins van en la raíz de cada carpeta.
        log: Logger del sensor que llama, para que los mensajes de degradación
            queden bajo su propio nombre.
    """
    available: dict[str, pathlib.Path] = {}
    for directory in plugin_dirs:
        try:
            if not directory.is_dir():
                continue
            entries = sorted(directory.iterdir())
        except OSError as exc:
            log.debug("No se pudo inspeccionar %s: %s", directory, exc)
            continue
        for entry in entries:
            try:
                if entry.is_file() and entry.suffix.lower() in PLUGIN_SUFFIXES:
                    available.setdefault(entry.name.casefold(), entry)
            except OSError as exc:
                log.debug("No se pudo inspeccionar %s: %s", entry, exc)
    return available


def _parse_subrecords(name: str, data: bytes) -> tuple[tuple[bytes, bytes], ...]:
    """Lee los subrecords del header, resolviendo sus tamaños extendidos."""
    subrecords: list[tuple[bytes, bytes]] = []
    offset = 0
    xxxx_size: int | None = None
    while offset < len(data):
        if offset + 6 > len(data):
            raise PluginHeaderError(f"{name}: subrecord TES4 truncado.")
        sig = data[offset : offset + 4]
        size = int.from_bytes(data[offset + 4 : offset + 6], "little")
        offset += 6
        if sig == b"XXXX":
            if size != 4:
                raise PluginHeaderError(f"{name}: subrecord XXXX inválido.")
            if offset + 4 > len(data):
                raise PluginHeaderError(f"{name}: subrecord XXXX truncado.")
            # XXXX extiende el tamaño del subrecord siguiente (raro en TES4,
            # pero el formato lo permite — manejo defensivo).
            xxxx_size = int.from_bytes(data[offset : offset + 4], "little")
            offset += 4
            continue
        real_size = xxxx_size if xxxx_size is not None else size
        xxxx_size = None
        if offset + real_size > len(data):
            raise PluginHeaderError(f"{name}: subrecord TES4 truncado.")
        subrecords.append((sig, data[offset : offset + real_size]))
        offset += real_size
    if xxxx_size is not None:
        raise PluginHeaderError(f"{name}: subrecord XXXX sin campo siguiente.")
    return tuple(subrecords)
