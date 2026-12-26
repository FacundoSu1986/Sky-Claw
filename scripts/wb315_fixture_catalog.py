"""Valida el catálogo portable de datos sintéticos v315, sin importar el motor GPL.

Sólo lee fixtures y su matriz. No ejecuta Wrye Bash ni decide cómo fusionar listas.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import struct
from typing import TypedDict, cast

from sky_claw.local.tools.plugin_semantic_compare import PluginSemanticoError, leer_estructura

SCENARIOS = ("merge", "delev", "delev-control", "relev", "relev-control")
INPUT_PLUGINS = ("SkyClawListBase.esp", "SkyClawFixtureA.esp", "SkyClawFixtureB.esp")
PATCH_NAME = "Bashed Patch, 0.esp"
MASTER_SHA256 = "2bbc77fdec35a70ef96b710f8c525e50a1db9e63e11a391a0eb9ee8f56d36107"
RECORD_IDS = {"LVLI": "01000800", "LVLN": "01000801", "LVSP": "01000802"}


class FixtureCatalogError(ValueError):
    """El catálogo o uno de sus datos no coincide con el inventario fijado."""


class ListRecord(TypedDict):
    """Observación de una lista sintética, con entradas nivel/FormID/cantidad."""

    form_id: str
    editor_id: str
    entries: list[list[int]]
    chance_none: int
    list_flags: int


class FixtureFile(TypedDict):
    """Archivo relativo a la raíz del catálogo y observaciones verificables."""

    plugin: str
    path: str
    sha256: str
    bytes: int
    masters: list[str]
    record_count: int
    records: dict[str, ListRecord]


class FixtureSource(TypedDict):
    """Fuente del patcher y etiquetas explícitas de la corrida histórica."""

    plugin: str
    tags: list[str]


class MasterPrerequisite(TypedDict):
    """Master externo que debe aportar el entorno autorizado de ejecución."""

    plugin: str
    sha256: str
    bundled: bool


class Scenario(TypedDict):
    """Fila portable para un controlador que prepare una ejecución bajo USVFS."""

    scenario: str
    order: list[str]
    sources: list[FixtureSource]
    expected_inputs: dict[str, str]
    inputs: list[FixtureFile]
    baseline: FixtureFile
    prerequisites: list[MasterPrerequisite]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise FixtureCatalogError(message)


def _describe_record(signature: str, form_id: int, canonical: bytes) -> ListRecord:
    # El comparador limpio de Sky-Claw antepone profundidad, ascendencia GRUP, flags y versión
    # al payload. Estos fixtures sólo contienen grupos top-level sin compresión.
    _require(canonical[0] == 1, "jerarquía de registro sintético inesperada")
    _require(canonical[9:13] == bytes(4), "flags de registro sintético inesperados")
    payload = canonical[17:]
    subrecords: dict[bytes, list[bytes]] = {}
    pos = 0
    while pos < len(payload):
        _require(pos + 6 <= len(payload), "subregistro de lista truncado")
        tag = payload[pos : pos + 4]
        size = struct.unpack_from("<H", payload, pos + 4)[0]
        _require(pos + 6 + size <= len(payload), "payload de lista truncado")
        subrecords.setdefault(tag, []).append(payload[pos + 6 : pos + 6 + size])
        pos += 6 + size
    _require(
        set(subrecords) == {b"EDID", b"OBND", b"LVLD", b"LVLF", b"LLCT", b"LVLO"},
        "subregistros ajenos al fixture de listas",
    )
    editor_id = ("SkyClawProbe" + signature).encode("ascii") + b"\0"
    _require(subrecords[b"EDID"] == [editor_id], "EDID ajeno al fixture sintético")
    _require(subrecords[b"OBND"] == [bytes(12)], "OBND ajeno al fixture sintético")
    _require(subrecords[b"LVLD"] == subrecords[b"LVLF"] == [b"\0"], "flags de lista inesperados")
    entries = []
    for value in subrecords[b"LVLO"]:
        _require(len(value) == 12, "LVLO sintético de longitud inesperada")
        level, reference, count = struct.unpack("<h2xIh2x", value)
        _require(0 < reference < 0x01000000, "referencia externa de LVLO inesperada")
        entries.append([level, reference, count])
    _require(subrecords[b"LLCT"] == [bytes([len(entries)])], "conteo LLCT inconsistente")
    return {
        "form_id": f"{form_id:08X}",
        "editor_id": editor_id[:-1].decode("ascii"),
        "entries": sorted(entries),
        "chance_none": 0,
        "list_flags": 0,
    }


def _validate_file(root: pathlib.Path, scenario: str, spec: FixtureFile, name: str) -> None:
    relative = f"{scenario}/{name}"
    _require(spec["plugin"] == name and spec["path"] == relative, f"ruta de fixture inesperada: {relative}")
    path = root / relative
    _require(not path.is_symlink() and path.resolve().is_relative_to(root.resolve()), "ruta de fixture fuera de raíz")
    data = path.read_bytes()
    _require(hashlib.sha256(data).hexdigest() == spec["sha256"], f"sha256 distinto: {relative}")
    _require(len(data) == spec["bytes"], f"tamaño distinto: {relative}")
    actual = leer_estructura(path)
    if name != PATCH_NAME:
        descriptions = []
        pos = 24
        end = 24 + struct.unpack_from("<I", data, 4)[0]
        while pos < end:
            size = struct.unpack_from("<H", data, pos + 4)[0]
            if data[pos : pos + 4] == b"SNAM":
                descriptions.append(data[pos + 6 : pos + 6 + size])
            pos += 6 + size
        description = b"Controlled synthetic conflicts\0"
        if name == INPUT_PLUGINS[2] and scenario in ("delev", "relev"):
            description = ("{{BASH:" + scenario.capitalize() + "}}\0").encode("ascii")
        _require(descriptions == [description], f"descripción o tags SNAM inesperados: {relative}")
    masters = ["Skyrim.esm"] + ([] if name == INPUT_PLUGINS[0] else [INPUT_PLUGINS[0]])
    _require(list(actual.masters) == spec["masters"] == masters, f"masters distintos: {relative}")
    _require(len(actual.registros) == spec["record_count"] == 3, f"conteo de registros distinto: {relative}")
    _require(
        {sig: f"{fid:08X}" for sig, fid in actual.registros} == RECORD_IDS,
        f"identidades ajenas a las listas sintéticas: {relative}",
    )
    observed = {}
    for (signature, form_id), records in actual.registros.items():
        _require(len(records) == 1, f"registro duplicado: {relative}")
        observed[signature] = _describe_record(signature, form_id, records[0])
    _require(observed == spec["records"], f"semántica distinta: {relative}")


def validate_catalog(root: pathlib.Path | str) -> list[Scenario]:
    """Devuelve las cinco filas tipadas después de verificar archivos y contratos.

    La validación es offline: el hash del master es una precondición declarada,
    no una comprobación de una instalación de Skyrim ni una corrida bajo USVFS.
    """
    base = pathlib.Path(root)
    try:
        matrix = json.loads((base / "matrix.json").read_text(encoding="utf-8"))
        _require(type(matrix["schema"]) is int and matrix["schema"] == 1, "schema de catálogo desconocido")
        rows = cast(list[Scenario], matrix["scenarios"])
        _require(tuple(row["scenario"] for row in rows) == SCENARIOS, "familia de escenarios incompleta o alterada")
        for row in rows:
            scenario = row["scenario"]
            _require(row["order"] == ["Skyrim.esm", *INPUT_PLUGINS], "orden de carga activo prebuild inesperado")
            tag = ["Delev"] if scenario == "delev" else ["Relev"] if scenario == "relev" else []
            _require(
                row["sources"] == [{"plugin": INPUT_PLUGINS[1], "tags": []}, {"plugin": INPUT_PLUGINS[2], "tags": tag}],
                "fuentes o tags inesperados",
            )
            _require(
                row["prerequisites"] == [{"plugin": "Skyrim.esm", "sha256": MASTER_SHA256, "bundled": False}],
                "precondición de master externo inesperada",
            )
            _require(
                [file["plugin"] for file in row["inputs"]] == list(INPUT_PLUGINS), "inventario de entradas inesperado"
            )
            _require(
                row["expected_inputs"] == {file["plugin"]: file["sha256"] for file in row["inputs"]},
                "hashes de entrada inconsistentes",
            )
            for spec, name in zip(row["inputs"], INPUT_PLUGINS, strict=True):
                _validate_file(base, scenario, spec, name)
            _validate_file(base, scenario, row["baseline"], PATCH_NAME)
        return rows
    except (OSError, KeyError, TypeError, IndexError, json.JSONDecodeError, PluginSemanticoError, struct.error) as exc:
        raise FixtureCatalogError(f"catálogo de fixtures inválido: {exc}") from exc
