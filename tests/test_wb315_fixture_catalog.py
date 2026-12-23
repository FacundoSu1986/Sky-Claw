"""Fixtures portables v315: inventario cerrado, semántica y rechazo de corrupción."""

from __future__ import annotations

import hashlib
import json
import pathlib
import shutil
import struct

import pytest
from scripts.wb315_fixture_catalog import SCENARIOS, FixtureCatalogError, validate_catalog

from sky_claw.local.tools.plugin_semantic_compare import comparar_plugins, leer_estructura

ROOT = pathlib.Path(__file__).parent / "fixtures" / "wb315_ll"
PLUGINS = ("SkyClawListBase.esp", "SkyClawFixtureA.esp", "SkyClawFixtureB.esp")
REFERENCIAS = {"LVLI": (1107019, 1100906, 1099618), "LVLN": (3764, 3763, 3762), "LVSP": (3666, 94874, 94498)}


def _matriz(root=ROOT):
    return json.loads((root / "matrix.json").read_text(encoding="utf-8"))


def test_catalogo_enumera_los_cinco_casos_y_solo_los_veinte_plugins_permitidos():
    casos = validate_catalog(ROOT)
    assert SCENARIOS == ("merge", "delev", "delev-control", "relev", "relev-control")
    assert tuple(caso["scenario"] for caso in casos) == SCENARIOS
    inventario = {f"{caso}/{nombre}" for caso in SCENARIOS for nombre in (*PLUGINS, "Bashed Patch, 0.esp")}
    assert {ruta.relative_to(ROOT).as_posix() for ruta in ROOT.rglob("*.esp")} == inventario
    assert {ruta.relative_to(ROOT).as_posix() for ruta in ROOT.rglob("*") if ruta.is_file()} == inventario | {
        "README.md",
        "matrix.json",
        "provenance.json",
    }
    for caso in casos:
        assert caso["order"] == ["Skyrim.esm", *PLUGINS]
        assert caso["expected_inputs"] == {entrada["plugin"]: entrada["sha256"] for entrada in caso["inputs"]}
        assert caso["prerequisites"] == [
            {
                "plugin": "Skyrim.esm",
                "sha256": "2bbc77fdec35a70ef96b710f8c525e50a1db9e63e11a391a0eb9ee8f56d36107",
                "bundled": False,
            }
        ]


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_registros_propios_y_resultado_esperado_por_lista(scenario):
    caso = next(c for c in validate_catalog(ROOT) if c["scenario"] == scenario)
    esperado_tags = ["Delev"] if scenario == "delev" else ["Relev"] if scenario == "relev" else []
    assert caso["sources"] == [
        {"plugin": "SkyClawFixtureA.esp", "tags": []},
        {"plugin": "SkyClawFixtureB.esp", "tags": esperado_tags},
    ]
    for indice, archivo in enumerate([*caso["inputs"], caso["baseline"]]):
        assert archivo["record_count"] == 3
        assert archivo["masters"] == ["Skyrim.esm"] + ([] if indice == 0 else ["SkyClawListBase.esp"])
        assert {firma: rec["form_id"] for firma, rec in archivo["records"].items()} == {
            "LVLI": "01000800",
            "LVLN": "01000801",
            "LVSP": "01000802",
        }
        for firma, (base, a, b) in REFERENCIAS.items():
            registros = archivo["records"][firma]
            assert registros["editor_id"] == "SkyClawProbe" + firma
            assert registros["chance_none"] == registros["list_flags"] == 0
            if indice == 0:
                refs = [base, a] if scenario.startswith("delev") else [base]
            elif indice == 1:
                refs = [base, a, b] if scenario.startswith("delev") else [base, a]
            elif indice == 2:
                refs = [a] if scenario.startswith("delev") else [base, b]
            else:
                refs = [a, b] if scenario == "delev" else [base, a, b]
            entradas = [
                [9 if ref == base else 1, ref, 2 if ref == base else 1]
                if (indice == 2 and scenario.startswith("relev")) or (indice == 3 and scenario == "relev")
                else [1, ref, 1]
                for ref in refs
            ]
            assert registros["entries"] == sorted(entradas)


def test_controles_comparten_listas_y_cabecera_b_declara_la_etiqueta():
    casos = {c["scenario"]: c for c in validate_catalog(ROOT)}
    for etiqueta in ("delev", "relev"):
        etiquetado, control = casos[etiqueta], casos[etiqueta + "-control"]
        for nombre in PLUGINS:
            assert comparar_plugins(
                leer_estructura(ROOT / etiqueta / nombre), leer_estructura(ROOT / (etiqueta + "-control") / nombre)
            ).equivalentes
            assert (etiquetado["expected_inputs"][nombre] == control["expected_inputs"][nombre]) is (
                nombre != PLUGINS[2]
            )
        tag = etiqueta.capitalize()
        assert ("{{BASH:" + tag + "}}\0").encode() in (ROOT / etiqueta / PLUGINS[2]).read_bytes()
        assert b"Controlled synthetic conflicts\0" in (ROOT / (etiqueta + "-control") / PLUGINS[2]).read_bytes()
        comparacion = comparar_plugins(
            leer_estructura(ROOT / etiquetado["baseline"]["path"]), leer_estructura(ROOT / control["baseline"]["path"])
        )
        assert comparacion.registros_distintos == (("LVLI", 0x01000800), ("LVLN", 0x01000801), ("LVSP", 0x01000802))


def test_hashes_y_procedencia_anclan_el_oraculo_historico_sin_acceder_al_host():
    procedencia = json.loads((ROOT / "provenance.json").read_text(encoding="utf-8"))
    evidencia = ROOT.parents[2] / procedencia["evidencia_historica"]
    assert (
        hashlib.sha256(evidencia.read_text(encoding="utf-8").encode("utf-8")).hexdigest()
        == procedencia["evidencia_historica_sha256"]
    )
    pares = {p["scenario"]: p for p in json.loads(evidencia.read_text())["parity"]["pairs"]}
    archivos = {a["path"]: a for a in procedencia["archivos"]}
    assert len(archivos) == 20
    for caso in validate_catalog(ROOT):
        assert caso["baseline"]["sha256"] == pares[caso["scenario"]]["artifact_sha256"][1]
        for archivo in [*caso["inputs"], caso["baseline"]]:
            assert archivos[archivo["path"]]["sha256"] == archivo["sha256"]
            assert archivos[archivo["path"]]["registros_bethesda_copiados"] == 0


@pytest.mark.parametrize("archivo", [*PLUGINS, "Bashed Patch, 0.esp"])
def test_catalogo_rechaza_cada_tipo_de_plugin_corrompido(tmp_path, archivo):
    copia = tmp_path / "catalogo"
    shutil.copytree(ROOT, copia)
    path = copia / "merge" / archivo
    path.write_bytes(path.read_bytes()[:-1] + b"X")
    with pytest.raises(FixtureCatalogError, match="sha256"):
        validate_catalog(copia)


@pytest.mark.parametrize(
    "mutacion", ["masters", "identidad", "entradas", "tags", "orden", "escenario", "ruta", "hash_entrada"]
)
def test_catalogo_rechaza_metadatos_inconsistentes(tmp_path, mutacion):
    copia = tmp_path / "catalogo"
    shutil.copytree(ROOT, copia)
    matriz = _matriz(copia)
    caso = matriz["scenarios"][0]
    if mutacion == "masters":
        caso["baseline"]["masters"] = ["Skyrim.esm"]
    elif mutacion == "identidad":
        caso["baseline"]["records"]["LVLI"]["form_id"] = "00000800"
    elif mutacion == "entradas":
        caso["baseline"]["records"]["LVLI"]["entries"][0][0] = 7
    elif mutacion == "tags":
        caso["sources"][1]["tags"] = ["Relev"]
    elif mutacion == "orden":
        caso["order"][1:3] = reversed(caso["order"][1:3])
    elif mutacion == "escenario":
        matriz["scenarios"].pop()
    elif mutacion == "ruta":
        caso["baseline"]["path"] = "../externo.esp"
    else:
        caso["expected_inputs"][PLUGINS[0]] = "0" * 64
    (copia / "matrix.json").write_text(json.dumps(matriz), encoding="utf-8")
    with pytest.raises(FixtureCatalogError):
        validate_catalog(copia)


@pytest.mark.parametrize("mutacion", ["masters", "identidad", "conteo", "entradas", "tags", "llct"])
def test_parser_rechaza_corrupcion_semantica_aunque_el_hash_se_recalcule(tmp_path, mutacion):
    copia = tmp_path / "catalogo"
    shutil.copytree(ROOT, copia)
    matriz = _matriz(copia)
    caso = matriz["scenarios"][0]
    spec = caso["inputs"][2] if mutacion == "tags" else caso["baseline"]
    path = copia / spec["path"]
    data = bytearray(path.read_bytes())
    if mutacion == "masters":
        offset = data.index(b"Skyrim.esm")
        data[offset] = ord("X")
    elif mutacion == "identidad":
        offset = data.index(b"GRUP") + 24
        struct.pack_into("<I", data, offset + 12, 0x00000800)
    elif mutacion == "conteo":
        offset = data.index(b"GRUP")
        del data[offset : offset + struct.unpack_from("<I", data, offset + 4)[0]]
    elif mutacion == "entradas":
        struct.pack_into("<h", data, data.index(b"LVLO") + 6, 7)
    elif mutacion == "tags":
        offset = data.index(b"Controlled synthetic conflicts")
        data[offset : offset + 30] = b"{{BASH:Relev}}".ljust(30, b" ")
    else:
        data[data.index(b"LLCT") + 6] = 8
    path.write_bytes(data)
    spec["sha256"] = hashlib.sha256(data).hexdigest()
    spec["bytes"] = len(data)
    if mutacion == "tags":
        caso["expected_inputs"][spec["plugin"]] = spec["sha256"]
    (copia / "matrix.json").write_text(json.dumps(matriz), encoding="utf-8")
    with pytest.raises(FixtureCatalogError):
        validate_catalog(copia)
