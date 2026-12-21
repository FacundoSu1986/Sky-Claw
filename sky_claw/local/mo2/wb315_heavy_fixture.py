"""Relleno neutral del escenario de laboratorio ``merge-heavy`` (timeout-active determinista).

Problema: con los fixtures del catálogo (3 registros por plugin) el motor de Wrye Bash está activo solo ~12 ms entre
``scan_start`` y ``build_done`` y su arranque varía ±0,5 s entre corridas (calibración nativa, 6 corridas): ningún
deadline fijo cae de forma fiable en una fase activa. Una base con miles de registros ALARGA esa ventana.

Diseño: el relleno son registros NUEVOS del plugin base (FormIDs con el índice del propio plugin; no hacen override de
nada), así que el parche resultante no cambia: la medición H8 en el host dio ``verification.json success=true`` y un
parche de salida de 3 registros con N = 2 000, 20 000 y 30 000 (generador real + motor real: escaneo de ~7,3 s a N = 30 000,
reproducible; ``buildPatch`` y ``safeSave`` de milisegundos: la palanca fiable es solo ``scanLoadMods``). Por eso el escenario comparte baseline y matriz semántica con
``merge``. A N = 60 000 el motor se cayó (0xC0000005): ``HEAVY_MAX_PER_SIGNATURE`` es un techo duro.

Este módulo es MIT y solo conoce el layout público del formato (``TES4``, ``GRUP``, subregistros); no importa ni copia
código del motor GPL. El catálogo validado (``scripts/wb315_fixture_catalog.py``: ``record_count == 3``, 5 escenarios) NO se
modifica: el pesado se deriva en memoria de la base del escenario ``merge`` y su identidad queda pineada por hash.
"""

from __future__ import annotations

import hashlib
import struct

HEAVY_SCENARIO = "merge-heavy"
HEAVY_BASE_SCENARIO = "merge"
HEAVY_BASE_PLUGIN = "SkyClawListBase.esp"
# Hash del plugin base del catálogo del que se deriva (tests/fixtures/wb315_ll/merge/SkyClawListBase.esp).
ORIGINAL_BASE_SHA256 = "6025d3f67f9015bd56a1dc695446b673b7f43354a2295981a19f0e83a590e19e"
HEAVY_PER_SIGNATURE = 30_000
HEAVY_MAX_PER_SIGNATURE = 30_000
# Hash del plugin pesado resultante con N = HEAVY_PER_SIGNATURE (identidad del escenario; cambia si cambia N o el formato).
HEAVY_BASE_SHA256 = "9e1a457ac20ac84da9c858e124ce282e3377128bce66585610e8a0d42b1e419d"
FILL_FORMID_START = 0x2000
_SIGNATURES = (b"LVLI", b"LVLN", b"LVSP")
_RECORD = struct.Struct("<4sIIIIHH")
_GROUP = struct.Struct("<4sI4sIII")


def _subrecords(payload: bytes) -> list[tuple[bytes, bytes]]:
    subs: list[tuple[bytes, bytes]] = []
    pos = 0
    while pos < len(payload):
        signature, size = struct.unpack_from("<4sH", payload, pos)
        subs.append((signature, payload[pos + 6 : pos + 6 + size]))
        pos += 6 + size
    if pos != len(payload):
        raise ValueError("base de entrada: subregistros truncados")
    return subs


def _sub(signature: bytes, data: bytes) -> bytes:
    return struct.pack("<4sH", signature, len(data)) + data


def build_heavy_base(original: bytes, per_signature: int) -> bytes:
    """Devuelve el plugin base con ``per_signature`` registros nuevos y neutrales por firma (LVLI/LVLN/LVSP)."""
    if type(per_signature) is not int or not 1 <= per_signature <= HEAVY_MAX_PER_SIGNATURE:
        raise ValueError(f"N fuera de rango: 1..{HEAVY_MAX_PER_SIGNATURE}")
    if hashlib.sha256(original).hexdigest() != ORIGINAL_BASE_SHA256:
        raise ValueError("la base de entrada no es la del catálogo validado")
    signature, size, flags, form_id, vc, version, unknown = _RECORD.unpack_from(original, 0)
    if signature != b"TES4":
        raise ValueError("base de entrada: falta TES4")
    header = _subrecords(original[24 : 24 + size])
    masters = sum(1 for sub, _ in header if sub == b"MAST")
    own_index = masters << 24  # el propio plugin: un registro con este índice NO sobreescribe a ningún master
    total_new = 3 * per_signature
    new_header = b""
    for sub, data in header:
        if sub == b"HEDR":
            number, count, next_id = struct.unpack("<fII", data)
            data = struct.pack("<fII", number, count + total_new, max(next_id, FILL_FORMID_START + total_new))
        new_header += _sub(sub, data)
    out = [_RECORD.pack(b"TES4", len(new_header), flags, form_id, vc, version, unknown) + new_header]
    pos = 24 + size
    seen: list[bytes] = []
    while pos < len(original):
        group, group_size, label, group_type, stamp, group_vc = _GROUP.unpack_from(original, pos)
        if group != b"GRUP" or group_type != 0 or label not in _SIGNATURES or pos + group_size > len(original):
            raise ValueError("base de entrada: estructura de grupos inesperada")
        records = original[pos + 24 : pos + group_size]
        if _RECORD.unpack_from(records, 0)[0] != label or 24 + _RECORD.unpack_from(records, 0)[1] != len(records):
            raise ValueError("base de entrada: se esperaba exactamente un registro por grupo")
        template = [item for item in _subrecords(records[24:]) if item[0] != b"EDID"]
        index = _SIGNATURES.index(label)
        parts = [records]
        for i in range(per_signature):
            payload = _sub(b"EDID", b"SkyClawFill" + label + str(i).encode("ascii") + b"\0")
            payload += b"".join(_sub(sub, data) for sub, data in template)
            fid = own_index | (FILL_FORMID_START + index * per_signature + i)
            parts.append(_RECORD.pack(label, len(payload), 0, fid, 0, version, 0) + payload)
        body = b"".join(parts)
        out.append(_GROUP.pack(b"GRUP", 24 + len(body), label, group_type, stamp, group_vc) + body)
        seen.append(label)
        pos += group_size
    if seen != list(_SIGNATURES):
        raise ValueError("base de entrada: faltan o sobran grupos")
    return b"".join(out)
