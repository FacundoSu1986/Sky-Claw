"""Pruebas TDD (AAA, negativas y de mutación) para inventario efectivo de EXE y reconciliación SBOM (PR-LIC-03A).

Cubre SBOM-01 a SBOM-08 sin ejecutar binarios reales ni importar módulos extraídos.
"""

from __future__ import annotations

import hashlib
import io
import json
import marshal
import os
import struct
import zipfile
import zlib
from pathlib import Path
from typing import Any

import pytest

from scripts import inventario_ejecutable as inv
from scripts import reconciliar_sbom as rec
from tests._spec_datas import leer_datas_del_spec, ruta_en_bundle

_RAIZ_REPO = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Helpers sintéticos para construir un CArchive + PYZ + base_library.zip válidos
# ---------------------------------------------------------------------------

_COOKIE_MAGIC = b"MEI\014\013\012\013\016"
_COOKIE_FMT = "!8sIIII64s"
_TOC_FMT = "!IIIIBc"
_TOC_LEN = struct.calcsize(_TOC_FMT)


def _construir_pyz_bytes(modulos: dict[str, tuple[int, bytes]]) -> bytes:
    """Construye un contenedor PYZ compatible con PyInstaller ZlibArchiveReader."""
    buf = io.BytesIO()
    # Cabecera PYZ: magic (4B) + python magic (4B) + toc_offset (4B) + padding (4B) = 16 bytes
    buf.write(b"PYZ\x00")
    buf.write(b"\xa7\x0d\x0d\x0a")  # magic py3.11 sintético (check_pymagic=False)
    toc_pos_placeholder = buf.tell()
    buf.write(struct.pack("!I", 0))
    buf.write(b"\x00\x00\x00\x00")

    toc_list: list[tuple[str, tuple[int, int, int]]] = []
    for nombre, (tipo_pkg, contenido) in modulos.items():
        comprimido = zlib.compress(contenido)
        pos = buf.tell()
        buf.write(comprimido)
        toc_list.append((nombre, (tipo_pkg, pos, len(comprimido))))

    toc_offset = buf.tell()
    buf.write(marshal.dumps(toc_list))
    buf.seek(toc_pos_placeholder)
    buf.write(struct.pack("!I", toc_offset))
    return buf.getvalue()


def _construir_zip_bytes(miembros: list[tuple[str, bytes]]) -> bytes:
    """Construye un ZIP en memoria preservando incluso nombres duplicados si se pasan."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for nombre, datos in miembros:
            zf.writestr(nombre, datos)
    return buf.getvalue()


def _construir_carchive_exe(
    destino: Path,
    entradas: list[tuple[str, bytes, str, bool]],
    *,
    bootloader: bytes = b"MZ" + b"\x00" * 126,
    forzar_uncompressed_len: dict[str, int] | None = None,
    forzar_offset: dict[str, int] | None = None,
) -> Path:
    """Construye un EXE sintético con bootloader + CArchive PyInstaller válido.

    Cada tupla en ``entradas`` es ``(nombre, datos_crudos, typecode, comprimir)``.
    """
    pkg = io.BytesIO()
    toc_entries: list[tuple[str, int, int, int, int, bytes]] = []

    for nombre, datos, typecode, comprimir in entradas:
        offset = pkg.tell()
        if forzar_offset and nombre in forzar_offset:
            offset = forzar_offset[nombre]
        payload = zlib.compress(datos) if comprimir else datos
        pkg.write(payload)
        uncomp_len = len(datos)
        if forzar_uncompressed_len and nombre in forzar_uncompressed_len:
            uncomp_len = forzar_uncompressed_len[nombre]
        toc_entries.append((nombre, offset, len(payload), uncomp_len, 1 if comprimir else 0, typecode.encode("ascii")))

    toc_offset = pkg.tell()
    toc_buf = io.BytesIO()
    for nombre, offset, length, uncomp_len, comp_flag, tc in toc_entries:
        name_bytes = nombre.encode("utf-8") + b"\x00"
        padded_len = ((_TOC_LEN + len(name_bytes) + 15) // 16) * 16
        pad = padded_len - _TOC_LEN - len(name_bytes)
        toc_buf.write(struct.pack(_TOC_FMT, padded_len, offset, length, uncomp_len, comp_flag, tc))
        toc_buf.write(name_bytes + b"\x00" * pad)

    toc_bytes = toc_buf.getvalue()
    pkg.write(toc_bytes)
    pkg_body = pkg.getvalue()
    cookie_len = struct.calcsize(_COOKIE_FMT)
    archive_len = len(pkg_body) + cookie_len
    cookie = struct.pack(
        _COOKIE_FMT,
        _COOKIE_MAGIC,
        archive_len,
        toc_offset,
        len(toc_bytes),
        311,
        b"python311.dll".ljust(64, b"\x00"),
    )
    destino.write_bytes(bootloader + pkg_body + cookie)
    return destino


def _entorno_limpio() -> list[rec.PaqueteEntorno]:
    """Entorno de build sintético limpio con paquetes redistribuidos, instalados sin uso y solo-build."""
    return [
        rec.PaqueteEntorno(
            nombre="pydantic",
            version="2.12.5",
            licencia_declarada="MIT",
            licencia_concluida="MIT",
            evidencia="METADATA dist-info",
            confianza="ALTA",
            procedencia="PyPI",
            estado_revision_juridica="VERIFICADO",
            archivos_record=("pydantic/__init__.py", "pydantic/main.py"),
            modulos_top_level=("pydantic",),
            solo_build=False,
        ),
        rec.PaqueteEntorno(
            nombre="orjson",
            version="3.11.9",
            licencia_declarada="MPL-2.0 AND (Apache-2.0 OR MIT)",
            licencia_concluida="MPL-2.0 AND (Apache-2.0 OR MIT)",
            evidencia="METADATA dist-info",
            confianza="ALTA",
            procedencia="PyPI",
            estado_revision_juridica="VERIFICADO",
            archivos_record=("orjson/__init__.py", "orjson/orjson.cp311-win_amd64.pyd"),
            modulos_top_level=("orjson",),
            solo_build=False,
        ),
        rec.PaqueteEntorno(
            nombre="pytest",
            version="8.3.5",
            licencia_declarada="MIT",
            licencia_concluida="MIT",
            evidencia="METADATA dist-info",
            confianza="ALTA",
            procedencia="PyPI",
            estado_revision_juridica="VERIFICADO",
            archivos_record=("pytest/__init__.py",),
            modulos_top_level=("pytest",),
            solo_build=True,
        ),
        rec.PaqueteEntorno(
            nombre="paquete-no-empaquetado",
            version="1.0.0",
            licencia_declarada="BSD-3-Clause",
            licencia_concluida="BSD-3-Clause",
            evidencia="METADATA dist-info",
            confianza="ALTA",
            procedencia="PyPI",
            estado_revision_juridica="VERIFICADO",
            archivos_record=("no_empaquetado/__init__.py",),
            modulos_top_level=("no_empaquetado",),
            solo_build=False,
        ),
    ]


def _exe_completo_limpio(
    tmp_path: Path,
    *,
    incluir_pendientes_sbom07: bool = False,
    incluir_mo2_bridge: bool = True,
    runtime: str | None = None,
    incluir_pe_version_cpython: bool = True,
    omitir_prefijo_spec: str | None = None,
) -> Path:
    """Construye un EXE sintético con CArchive + PYZ + base_library.zip + datas de sky_claw.spec.

    ``omitir_prefijo_spec`` quita del CArchive toda entrada cubierta por ese prefijo de datas, para
    simular un build al que le faltó una entrada de ``datas``.
    """
    pyz_modulos: dict[str, tuple[int, bytes]] = {
        "sky_claw": (1, b"pyc-skyclaw"),
        "pydantic": (1, b"pyc-pydantic"),
        "pydantic.main": (0, b"pyc-pydantic-main"),
        "orjson": (1, b"pyc-orjson"),
    }
    if incluir_pendientes_sbom07:
        pyz_modulos["sky_claw.local.assets.auto_parallax_regla"] = (0, b"pyc-ap")

    pyz_bytes = _construir_pyz_bytes(pyz_modulos)
    base_lib_bytes = _construir_zip_bytes(
        [
            ("encodings/__init__.pyc", b"stdlib-enc"),
            ("json/__init__.pyc", b"stdlib-json"),
        ]
    )
    python_dll_bytes = (
        _construir_dll_python_con_pe_version(3, 11, 9) if incluir_pe_version_cpython else b"cpython-dll-sin-pe"
    )

    entradas: list[tuple[str, bytes, str, bool]] = [
        ("struct", b"boot-struct", "m", True),
        ("pyimod01_archive", b"boot-archive", "m", True),
        ("sky_claw/__main__", b"entry-script", "s", True),
        ("PYZ-00.pyz", pyz_bytes, "z", False),
        ("base_library.zip", base_lib_bytes, "x", False),
        ("python311.dll", python_dll_bytes, "b", True),
        ("orjson/orjson.cp311-win_amd64.pyd", b"orjson-pyd", "b", True),
        ("sky_claw/app/gui/styles.css", b"body{}", "x", True),
        ("sky_claw/app/security/security_policy.yaml", b"domains: []", "x", True),
        ("sky_claw/local/xedit/scripts/list_all_conflicts.pas", b"unit x;", "x", True),
        ("sky_claw/local/tools/synthesis_shim_fuentes/Program.cs", b"class P{}", "x", True),
        ("sky_claw/app/gui/assets/fonts/cinzel-test.woff2", b"wOF2-bytes", "x", True),
        # Carga legal (GPLv3 §4/§6): LICENSE, avisos y manifest viajan bajo sky_claw/legal.
        ("sky_claw/legal/LICENSE", b"GNU GENERAL PUBLIC LICENSE", "x", True),
        ("sky_claw/legal/THIRD_PARTY_NOTICES.md", b"# Notices", "x", True),
        ("sky_claw/legal/licenses/third_party/manifest.json", b"{}", "x", True),
    ]
    if runtime is not None:
        entradas.append((runtime, b"ms-vcrt-bytes", "b", True))
    if incluir_mo2_bridge:
        entradas.append(("sky_claw/local/mo2/plugin_bundle/skyclaw_bridge/protocol.py", b"x=1", "x", True))
    if incluir_pendientes_sbom07:
        entradas.append(("sky_claw/app/gui/assets/dragon_hero_bg.jpg", b"\xff\xd8\xff-dragon", "x", False))
    if omitir_prefijo_spec is not None:
        entradas = [
            e for e in entradas if not (e[0] == omitir_prefijo_spec or e[0].startswith(omitir_prefijo_spec + "/"))
        ]

    return _construir_carchive_exe(tmp_path / "SkyClawApp.exe", entradas)


# ---------------------------------------------------------------------------
# 1. Pruebas positivas (AAA) — Cobertura real, determinismo, SPDX 2.3 y SBOM-07
# ---------------------------------------------------------------------------


def test_inventario_recursivo_cubre_carchive_pyz_base_library_y_distingue_hashes(tmp_path: Path) -> None:
    # Arrange
    exe = _exe_completo_limpio(tmp_path)

    # Act
    inventario = inv.inventariar_ejecutable(exe)

    # Assert
    assert inventario["exe"]["sha256"] == hashlib.sha256(exe.read_bytes()).hexdigest()
    assert inventario["bootloader"]["bytes"] == 128
    assert len(inventario["bootloader"]["sha256"]) == 64

    contenedores = {e["container"] for e in inventario["entries"]}
    assert {"CArchive", "PYZ:PYZ-00.pyz", "ZIP:base_library.zip"} <= contenedores

    # Verifica que packed_sha256 y extracted_sha256 se distinguen cuando hay compresión
    entrada_css = next(e for e in inventario["entries"] if e["name"] == "sky_claw/app/gui/styles.css")
    assert entrada_css["packed_sha256"] != entrada_css["extracted_sha256"]
    assert entrada_css["extracted_sha256"] == hashlib.sha256(b"body{}").hexdigest()
    assert inventario["opaque_containers"] == []


def test_inventario_es_determinista_para_entradas_identicas(tmp_path: Path) -> None:
    # Arrange
    exe = _exe_completo_limpio(tmp_path)

    # Act
    inv_a = inv.inventariar_ejecutable(exe)
    inv_b = inv.inventariar_ejecutable(exe)

    # Assert
    assert json.dumps(inv_a, sort_keys=True) == json.dumps(inv_b, sort_keys=True)


def test_reconciliacion_limpia_genera_spdx_23_valido_y_distingue_instalados_vs_redistribuidos(tmp_path: Path) -> None:
    # Arrange
    exe = _exe_completo_limpio(tmp_path, incluir_mo2_bridge=False)
    inventario = inv.inventariar_ejecutable(exe)
    inventario["exe"]["python_version_binary"] = "3.11.9"
    entorno = _entorno_limpio()
    lock = {"pydantic": "2.12.5", "orjson": "3.11.8"}  # drift deliberado en orjson (SBOM-08)

    # Act
    sbom, reporte, codigo = rec.reconciliar(
        inventario,
        entorno,
        lock_versiones=lock,
        build_python_version="3.11.9",
        creado_en="2026-11-26T18:00:00Z",
    )

    # Assert
    assert codigo == 0, reporte
    assert reporte["gate_passed"] is True
    assert rec.validar_spdx_23(sbom) == []
    assert sbom["spdxVersion"] == "SPDX-2.3"
    assert sbom["dataLicense"] == "CC0-1.0"

    # Paquetes redistribuidos vs instalados no empaquetados vs solo-build (SBOM-03)
    assert set(reporte["packages_summary"]["redistributed"]) == {"orjson", "pydantic"}
    assert "paquete-no-empaquetado" in reporte["packages_summary"]["installed_not_redistributed"]
    assert "pytest" in reporte["packages_summary"]["build_only"]

    # Drift diagnóstico respecto a requirements.lock (SBOM-08)
    assert reporte["lock_drift"] == [{"package": "orjson", "installed": "3.11.9", "locked": "3.11.8"}]


def test_lic05_inventario_con_dragon_hero_auto_parallax_y_mo2_bridge_pasa_gate_sbom(tmp_path: Path) -> None:
    """PR-LIC-05 (TDD): inventario con dragon_hero_bg.jpg, auto_parallax_regla y skyclaw_bridge pasa el gate."""
    # Arrange
    pyz_bytes = _construir_pyz_bytes(
        {
            "sky_claw": (1, b"pyc-skyclaw"),
            "pydantic": (1, b"pyc-pydantic"),
            "pydantic.main": (0, b"pyc-pydantic-main"),
            "orjson": (1, b"pyc-orjson"),
            "sky_claw.local.assets.auto_parallax_regla": (0, b"pyc-ap"),
        }
    )
    base_lib = _construir_zip_bytes(
        [
            ("encodings/__init__.pyc", b"stdlib-enc"),
            ("json/__init__.pyc", b"stdlib-json"),
        ]
    )
    exe_lic05 = _construir_carchive_exe(
        tmp_path / "SkyClawApp_lic05.exe",
        [
            ("struct", b"boot-struct", "m", True),
            ("pyimod01_archive", b"boot-archive", "m", True),
            ("sky_claw/__main__", b"entry-script", "s", True),
            ("PYZ-00.pyz", pyz_bytes, "z", False),
            ("base_library.zip", base_lib, "x", False),
            ("python311.dll", _construir_dll_python_con_pe_version(3, 11, 9), "b", True),
            ("orjson/orjson.cp311-win_amd64.pyd", b"orjson-pyd", "b", True),
            ("sky_claw/app/gui/styles.css", b"body{}", "x", True),
            ("sky_claw/app/gui/assets/dragon_hero_bg.jpg", b"\xff\xd8\xff-dragon", "x", False),
            ("sky_claw/app/security/security_policy.yaml", b"domains: []", "x", True),
            ("sky_claw/local/xedit/scripts/list_all_conflicts.pas", b"unit x;", "x", True),
            ("sky_claw/local/tools/synthesis_shim_fuentes/Program.cs", b"class P{}", "x", True),
            ("sky_claw/app/gui/assets/fonts/cinzel-test.woff2", b"wOF2-bytes", "x", True),
            ("sky_claw/local/mo2/plugin_bundle/skyclaw_bridge/protocol.py", b"x=1", "x", True),
        ],
    )
    inventario = inv.inventariar_ejecutable(exe_lic05)
    inventario["exe"]["python_version_binary"] = "3.11.9"

    # Act
    sbom, reporte, codigo = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        build_python_version="3.11.9",
        creado_en="2026-12-05T18:00:00Z",
    )

    # Assert
    assert codigo == 0, reporte
    assert reporte["gate_passed"] is True
    assert not any(b.startswith("pending_legal_review") for b in reporte["blockers"])
    assert not any(b.startswith("mo2_integration_boundary") for b in reporte["blockers"])
    assert rec.validar_spdx_23(sbom) == []

    entradas_por_nombre = {e["name"]: e for e in inventario["entries"]}
    assert entradas_por_nombre["sky_claw/app/gui/assets/dragon_hero_bg.jpg"]["redistribution_rights_status"] == (
        "OWNER_DECLARED_AI_ORIGIN"
    )
    assert entradas_por_nombre["sky_claw.local.assets.auto_parallax_regla"]["redistribution_rights_status"] == (
        "GPL3_ONLY_ATTRIBUTED"
    )

    assets_dir = Path(__file__).resolve().parent.parent / "sky_claw" / "app" / "gui" / "assets"
    assert (assets_dir / "dragon_hero_bg.jpg").is_file()
    assert not any("alduin" in p.name.lower() for p in assets_dir.iterdir())
    assert not (assets_dir / "parchment.png").exists()
    assert not (assets_dir / "stone_bg.png").exists()


def test_lic05_sbom_preserva_paquetes_spdx_de_auto_parallax_y_dragon_hero(tmp_path: Path) -> None:
    """PR-LIC-05 (TDD): GPL3_ONLY_ATTRIBUTED y OWNER_DECLARED_AI_ORIGIN deben emitirse en el SPDX."""
    # Arrange
    exe = _exe_completo_limpio(tmp_path, incluir_pendientes_sbom07=True, incluir_mo2_bridge=False)
    inventario = inv.inventariar_ejecutable(exe)
    inventario["exe"]["python_version_binary"] = "3.11.9"

    # Act
    sbom, reporte, codigo = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        build_python_version="3.11.9",
        creado_en="2026-12-05T18:20:00Z",
    )

    # Assert
    assert codigo == 0, reporte
    assert reporte["gate_passed"] is True
    assert rec.validar_spdx_23(sbom) == []

    paquetes = sbom["packages"]
    pkg_ap = next((p for p in paquetes if "auto_parallax_regla" in p["name"]), None)
    assert pkg_ap is not None, "auto_parallax_regla no puede desaparecer del SPDX"
    assert pkg_ap["licenseConcluded"] == "GPL-3.0-only"
    assert "doodlum" in pkg_ap.get("comment", "").lower()
    # El original (COPYING y src/XSEPlugin.cpp) no trae línea de copyright del autor: el SBOM no la
    # inventa. Dato desconocido => NOASSERTION, igual que el resto de paquetes sin copyright verificado.
    assert pkg_ap["copyrightText"] == "NOASSERTION"
    assert "hakasapl" not in json.dumps(pkg_ap).lower()
    assert pkg_ap["licenseDeclared"] == "GPL-3.0-only"

    pkg_hero = next((p for p in paquetes if "dragon_hero_bg.jpg" in p["name"]), None)
    assert pkg_hero is not None, "dragon_hero_bg.jpg no puede desaparecer del SPDX"
    assert "owner-generated, Grok Imagine" in pkg_hero.get("comment", "")

    # La ruta canónica en CArchive sí recibe GPL3_ONLY_ATTRIBUTED, pero un archivo homónimo de terceros no
    cat_canon, orig_canon, der_canon = inv._clasificar_entrada_base(
        "sky_claw/local/assets/auto_parallax_regla.py",
        "x",
        "CArchive",
    )
    assert (cat_canon, orig_canon, der_canon) == (
        inv.CategoriaComponente.FIRST_PARTY_CODE.value,
        inv.OrigenTecnico.ADAPTACION_UPSTREAM_GPL.value,
        inv.EstadoDerechosRedistribucion.GPL3_ONLY_ATTRIBUTED.value,
    )
    _, _, der_ajeno = inv._clasificar_entrada_base("vendor/auto_parallax_regla.py", "x", "CArchive")
    assert der_ajeno != inv.EstadoDerechosRedistribucion.GPL3_ONLY_ATTRIBUTED.value


def test_sbom07_clasifica_dragon_hero_y_auto_parallax_con_estados_resueltos(tmp_path: Path) -> None:
    # Arrange
    exe = _exe_completo_limpio(tmp_path, incluir_pendientes_sbom07=True, incluir_mo2_bridge=False)
    inventario = inv.inventariar_ejecutable(exe)
    inventario["exe"]["python_version_binary"] = "3.11.9"

    # Act
    sbom, reporte, codigo = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        build_python_version="3.11.9",
        creado_en="2026-11-26T18:00:00Z",
    )

    # Assert — PR-LIC-05: dragon_hero_bg.jpg y auto_parallax_regla resueltos por decisión del propietario
    assert codigo == 0, reporte
    assert reporte["gate_passed"] is True
    assert reporte["pending_legal_review"] == []
    assert rec.validar_spdx_23(sbom) == []

    entradas = {e["name"]: e for e in inventario["entries"]}
    assert entradas["sky_claw/app/gui/assets/dragon_hero_bg.jpg"]["redistribution_rights_status"] == (
        "OWNER_DECLARED_AI_ORIGIN"
    )
    assert entradas["sky_claw/app/gui/assets/dragon_hero_bg.jpg"]["technical_origin"] == "IA_DECLARADA_O_C2PA"
    assert entradas["sky_claw.local.assets.auto_parallax_regla"]["redistribution_rights_status"] == (
        "GPL3_ONLY_ATTRIBUTED"
    )
    assert entradas["sky_claw.local.assets.auto_parallax_regla"]["technical_origin"] == "ADAPTACION_UPSTREAM_GPL"


# ---------------------------------------------------------------------------
# 2. Pruebas negativas de seguridad del extractor (SBOM-02) y fail-closed
# ---------------------------------------------------------------------------


def test_archivo_truncado_o_corrupto_falla_cerrado(tmp_path: Path) -> None:
    # Arrange
    exe_roto = tmp_path / "roto.exe"
    exe_roto.write_bytes(b"MZ-no-tiene-cookie-pyinstaller")

    # Act & Assert
    with pytest.raises(inv.InventarioError, match="CArchive|cookie|corrupto"):
        inv.inventariar_ejecutable(exe_roto)


def test_offset_invalido_en_toc_falla_cerrado(tmp_path: Path) -> None:
    # Arrange
    exe = _construir_carchive_exe(
        tmp_path / "offset_malo.exe",
        [("dato.txt", b"hola", "x", False)],
        forzar_offset={"dato.txt": 999_999_999},
    )

    # Act & Assert
    with pytest.raises(inv.InventarioError, match="offset|rango"):
        inv.inventariar_ejecutable(exe)


def test_entradas_duplicadas_y_colision_case_insensitive_fallan_cerrado(tmp_path: Path) -> None:
    # Arrange — colisión de mayúsculas/minúsculas en Windows
    exe = _construir_carchive_exe(
        tmp_path / "colision.exe",
        [
            ("Foo.dll", b"aaa", "b", False),
            ("foo.dll", b"bbb", "b", False),
        ],
    )

    # Act & Assert
    with pytest.raises(inv.InventarioError, match="duplicad|colisi"):
        inv.inventariar_ejecutable(exe)


def test_limite_de_descompresion_bloquea_zip_bomb(tmp_path: Path) -> None:
    # Arrange — payload muy compresible que excede el límite configurado (incluso mintiendo uncomp_len en TOC)
    bomba = b"A" * 50_000
    exe = _construir_carchive_exe(
        tmp_path / "bomba.exe",
        [("grande.dat", bomba, "x", True)],
    )
    exe_mentiroso = _construir_carchive_exe(
        tmp_path / "bomba_mentirosa.exe",
        [("grande.dat", bomba, "x", True)],
        forzar_uncompressed_len={"grande.dat": 128},
    )
    limites = inv.LimitesDeExtraccion(max_entry_bytes=4_096, max_total_bytes=8_192, max_depth=3)

    # Act & Assert
    with pytest.raises(inv.InventarioError, match="límite|descompresión|excede"):
        inv.inventariar_ejecutable(exe, limites=limites)
    with pytest.raises(inv.InventarioError, match="límite|descompresión|excede"):
        inv.inventariar_ejecutable(exe_mentiroso, limites=limites)


def test_contenedor_anidado_opaco_o_desconocido_falla_cerrado_en_reconciliacion(tmp_path: Path) -> None:
    # Arrange — archivo .7z anidado dentro de CArchive (no inspeccionable como ZIP/PYZ)
    exe = _construir_carchive_exe(
        tmp_path / "opaco.exe",
        [
            ("PYZ-00.pyz", _construir_pyz_bytes({"sky_claw": (1, b"pyc")}), "z", False),
            ("base_library.zip", _construir_zip_bytes([("json/__init__.pyc", b"j")]), "x", False),
            ("sky_claw/app/gui/styles.css", b"body{}", "x", True),
            ("sky_claw/app/security/security_policy.yaml", b"a: 1", "x", True),
            ("sky_claw/local/xedit/scripts/x.pas", b"unit x;", "x", True),
            ("sky_claw/local/tools/synthesis_shim_fuentes/Program.cs", b"class P{}", "x", True),
            ("oculto.7z", b"7z\xbc\xaf\x27\x1c-datos-opacos", "x", False),
        ],
    )
    inventario = inv.inventariar_ejecutable(exe)

    # Act
    _, reporte, codigo = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        build_python_version="3.11.9",
        creado_en="2026-11-26T18:00:00Z",
    )

    # Assert
    assert codigo == 1
    assert reporte["gate_passed"] is False
    assert any(b.startswith("opaque_containers=") for b in reporte["blockers"])
    assert "oculto.7z" in [c["name"] for c in reporte["opaque_containers"]]


def test_atribucion_ambigua_de_modulo_falla_cerrado(tmp_path: Path) -> None:
    # Arrange — dos paquetes reclaman el mismo módulo top-level sin ruta RECORD desambiguadora
    exe = _construir_carchive_exe(
        tmp_path / "ambiguo.exe",
        [
            ("PYZ-00.pyz", _construir_pyz_bytes({"sky_claw": (1, b"a"), "duplicado.sub": (0, b"b")}), "z", False),
            ("base_library.zip", _construir_zip_bytes([("json/__init__.pyc", b"j")]), "x", False),
        ],
    )
    inventario = inv.inventariar_ejecutable(exe)
    entorno = _entorno_limpio() + [
        rec.PaqueteEntorno(
            nombre="duplicado-a",
            version="1.0.0",
            licencia_declarada="MIT",
            licencia_concluida="MIT",
            evidencia="METADATA dist-info",
            confianza="ALTA",
            procedencia="PyPI",
            estado_revision_juridica="VERIFICADO",
            archivos_record=(),
            modulos_top_level=("duplicado",),
            solo_build=False,
        ),
        rec.PaqueteEntorno(
            nombre="duplicado-b",
            version="2.0.0",
            licencia_declarada="MIT",
            licencia_concluida="MIT",
            evidencia="METADATA dist-info",
            confianza="ALTA",
            procedencia="PyPI",
            estado_revision_juridica="VERIFICADO",
            archivos_record=(),
            modulos_top_level=("duplicado",),
            solo_build=False,
        ),
    ]

    # Act
    _, reporte, codigo = rec.reconciliar(inventario, entorno, creado_en="2026-11-26T18:00:00Z")

    # Assert
    assert codigo == 1
    assert reporte["gate_passed"] is False
    assert any(a["name"] == "duplicado.sub" for a in reporte["ambiguous_attributions"])


def test_componente_en_exe_ausente_del_entorno_falla_cerrado(tmp_path: Path) -> None:
    # Arrange — el EXE contiene módulo "fantasma" que no existe en el entorno declarado
    exe = _construir_carchive_exe(
        tmp_path / "fantasma.exe",
        [
            ("PYZ-00.pyz", _construir_pyz_bytes({"sky_claw": (1, b"a"), "fantasma": (1, b"b")}), "z", False),
            ("base_library.zip", _construir_zip_bytes([("json/__init__.pyc", b"j")]), "x", False),
            ("sky_claw/app/gui/styles.css", b"body{}", "x", True),
            ("sky_claw/app/security/security_policy.yaml", b"a: 1", "x", True),
            ("sky_claw/local/xedit/scripts/x.pas", b"unit x;", "x", True),
            ("sky_claw/local/tools/synthesis_shim_fuentes/Program.cs", b"class P{}", "x", True),
        ],
    )
    inventario = inv.inventariar_ejecutable(exe)

    # Act
    _, reporte, codigo = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        build_python_version="3.11.9",
        creado_en="2026-11-26T18:00:00Z",
    )

    # Assert
    assert codigo == 1
    assert any(b.startswith("unidentified_entries=") for b in reporte["blockers"])
    assert any(u["name"] == "fantasma" for u in reporte["unidentified"])


def test_licencia_desconocida_o_contradictoria_impide_pass_y_preserva_reporte(tmp_path: Path) -> None:
    # Arrange
    exe = _exe_completo_limpio(tmp_path)
    inv_path = tmp_path / "inventory.json"
    env_path = tmp_path / "env.json"
    sbom_path = tmp_path / "sbom.spdx.json"
    rep_path = tmp_path / "reconciliation_report.json"

    inventario = inv.inventariar_ejecutable(exe)
    inv.escribir_inventario(inventario, inv_path)

    entorno = _entorno_limpio()
    entorno[0] = rec.PaqueteEntorno(
        nombre="pydantic",
        version="2.12.5-sin-verificar",
        licencia_declarada="NOASSERTION",
        licencia_concluida="NOASSERTION",
        evidencia="METADATA vacía",
        confianza="BAJA",
        procedencia="PyPI",
        estado_revision_juridica="PENDIENTE",
        archivos_record=("pydantic/__init__.py", "pydantic/main.py"),
        modulos_top_level=("pydantic",),
        solo_build=False,
    )
    env_path.write_text(json.dumps([p.como_dict() for p in entorno]), encoding="utf-8")

    # Act — invocación CLI real: debe fallar (exit 1) PERO conservar sbom y reporte en disco (SBOM-05)
    codigo = rec.main(
        [
            "--inventory",
            str(inv_path),
            "--env-json",
            str(env_path),
            "--sbom-out",
            str(sbom_path),
            "--report-out",
            str(rep_path),
        ]
    )

    # Assert
    assert codigo == 1
    assert sbom_path.is_file()
    assert rep_path.is_file()
    reporte = json.loads(rep_path.read_text(encoding="utf-8"))
    assert reporte["gate_passed"] is False
    assert any(x["package"] == "pydantic" for x in reporte["license_uncertainties"])


def test_validador_spdx_rechaza_sbom_vacio_o_sha_ceros() -> None:
    # Arrange — réplica del defecto histórico de v0.2.4
    sbom_v024_roto: dict[str, Any] = {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": "dist/",
        "documentNamespace": "https://example.invalid/sbom",
        "creationInfo": {"created": "2026-06-24T21:35:39Z", "creators": ["Tool: syft"]},
        "packages": [
            {
                "SPDXID": "SPDXRef-Package-Exe",
                "name": "SkyClawApp.exe",
                "versionInfo": "UNKNOWN",
                "downloadLocation": "NOASSERTION",
                "filesAnalyzed": False,
                "licenseConcluded": "NOASSERTION",
                "licenseDeclared": "NOASSERTION",
            }
        ],
        "files": [
            {
                "SPDXID": "SPDXRef-File-Exe",
                "fileName": "SkyClawApp.exe",
                "checksums": [{"algorithm": "SHA1", "checksumValue": "0" * 40}],
            }
        ],
        "relationships": [],
    }

    # Act
    errores = rec.validar_spdx_23(sbom_v024_roto)

    # Assert
    assert len(errores) >= 3
    assert any("SHA256" in e or "ceros" in e for e in errores)
    assert any("DESCRIBES" in e for e in errores)


def test_registro_sha256_distinto_al_exe_falla_cerrado(tmp_path: Path) -> None:
    # Arrange
    exe = _exe_completo_limpio(tmp_path)
    reg = tmp_path / "sha256.json"
    reg.write_text(json.dumps({"archivo": exe.name, "sha256": "f" * 64, "bytes": exe.stat().st_size}), encoding="utf-8")

    # Act & Assert
    with pytest.raises(inv.InventarioError, match="SHA-256"):
        inv.inventariar_ejecutable(exe, registro_sha256=reg)


def test_fallo_al_escribir_inventario_en_destino_invalido_falla_cerrado(tmp_path: Path) -> None:
    # Arrange — destino apunta a un directorio existente (no a un archivo)
    exe = _exe_completo_limpio(tmp_path)
    inventario = inv.inventariar_ejecutable(exe)

    # Act & Assert
    with pytest.raises(inv.InventarioError, match="escribir"):
        inv.escribir_inventario(inventario, tmp_path)


def test_ancla_datas_de_sky_claw_spec_cubiertos_por_clasificador() -> None:
    """Cada entrada de ``datas`` del spec real tiene su prefijo esperado, y ninguno sobra (igualdad, no muestreo).

    El prefijo es la ruta que la entrada ocupa en el bundle: un directorio queda bajo su destino y un
    archivo como ``destino/<nombre>``. Así una data nueva (p. ej. ``LICENSE`` en ``sky_claw/legal``) que no
    sume su prefijo deja de pasar ``--check-spec-datas`` en silencio y rompe este test.
    """
    # Arrange — sky_claw.spec real del repo, leído por AST
    derivados = [
        ruta_en_bundle(_RAIZ_REPO, origen, destino)
        for origen, destino in leer_datas_del_spec(_RAIZ_REPO / "sky_claw.spec")
    ]

    # Act & Assert
    assert len(inv.PREFIJOS_DATAS_ESPERADOS_SPEC) == len(set(inv.PREFIJOS_DATAS_ESPERADOS_SPEC))
    assert set(inv.PREFIJOS_DATAS_ESPERADOS_SPEC) == set(derivados)
    assert {"sky_claw/legal/LICENSE", "sky_claw/legal/THIRD_PARTY_NOTICES.md"} <= set(inv.PREFIJOS_DATAS_ESPERADOS_SPEC)


def _reconciliar_con_datas_del_spec(exe: Path) -> dict[str, Any]:
    inventario = inv.inventariar_ejecutable(exe)
    inventario["exe"]["python_version_binary"] = "3.11.9"
    _, reporte, _ = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        lock_versiones={"pydantic": "2.12.5", "orjson": "3.11.8"},
        spec_datas_esperados=inv.PREFIJOS_DATAS_ESPERADOS_SPEC,
        build_python_version="3.11.9",
        creado_en="2026-11-26T18:00:00Z",
    )
    return reporte


def test_check_spec_datas_acepta_exe_con_todas_las_datas_incluida_la_carga_legal(tmp_path: Path) -> None:
    # Arrange — control positivo de los negativos enumerados de abajo
    exe = _exe_completo_limpio(tmp_path)

    # Act
    reporte = _reconciliar_con_datas_del_spec(exe)

    # Assert
    assert reporte["missing_spec_datas"] == []
    assert not any(b.startswith("missing_spec_datas=") for b in reporte["blockers"])


@pytest.mark.parametrize("prefijo", inv.PREFIJOS_DATAS_ESPERADOS_SPEC)
def test_check_spec_datas_bloquea_exe_al_que_le_falta_cualquier_data_del_spec(tmp_path: Path, prefijo: str) -> None:
    # Arrange — un build sin esa entrada de datas (p. ej. sin sky_claw/legal/LICENSE)
    exe = _exe_completo_limpio(tmp_path, omitir_prefijo_spec=prefijo)

    # Act
    reporte = _reconciliar_con_datas_del_spec(exe)

    # Assert — bloqueo técnico (no jurídico): frena el job build de CI y la release
    assert reporte["missing_spec_datas"] == [prefijo]
    assert "missing_spec_datas=1" in reporte["blockers"]


# ---------------------------------------------------------------------------
# 3. Pruebas adversariales R1 (F01–F06 y hallazgos Codex)
# ---------------------------------------------------------------------------


def _construir_pyz_desde_lista_toc(
    toc_raw: list[tuple[str, tuple[int, int, int]]],
    cuerpo_datos: bytes = b"",
) -> bytes:
    """Construye un PYZ crudo permitiendo duplicados o offsets arbitrarios para pruebas negativas (F06)."""
    buf = io.BytesIO()
    buf.write(b"PYZ\x00")
    buf.write(b"\xa7\x0d\x0d\x0a")
    toc_pos_placeholder = buf.tell()
    buf.write(struct.pack("!I", 0))
    buf.write(b"\x00\x00\x00\x00")
    buf.write(cuerpo_datos)
    toc_offset = buf.tell()
    buf.write(marshal.dumps(toc_raw))
    buf.seek(toc_pos_placeholder)
    buf.write(struct.pack("!I", toc_offset))
    return buf.getvalue()


def test_f01_rechaza_inventario_vacio_o_sin_entries() -> None:
    # Arrange — inventario sin entradas o con lista vacía no puede pasar el gate (F01)
    inv_vacio: dict[str, Any] = {
        "schema_version": 1,
        "exe": {"name": "SkyClawApp.exe", "bytes": 1024, "sha256": "a" * 64},
        "bootloader": {"bytes": 128, "sha256": "b" * 64},
        "opaque_containers": [],
        "entry_count": 0,
        "entries": [],
    }
    inv_sin_entries: dict[str, Any] = {
        "schema_version": 1,
        "exe": {"name": "SkyClawApp.exe", "bytes": 1024, "sha256": "a" * 64},
        "bootloader": {"bytes": 128, "sha256": "b" * 64},
    }

    # Act
    _, rep_vacio, cod_vacio = rec.reconciliar(inv_vacio, _entorno_limpio(), creado_en="2026-11-26T18:00:00Z")
    _, rep_sin, cod_sin = rec.reconciliar(inv_sin_entries, _entorno_limpio(), creado_en="2026-11-26T18:00:00Z")

    # Assert
    assert cod_vacio == 1
    assert rep_vacio["gate_passed"] is False
    assert rep_vacio["technical_inventory_complete"] is False
    assert cod_sin == 1
    assert rep_sin["gate_passed"] is False
    assert rep_sin["technical_inventory_complete"] is False


def test_f01_rechaza_entry_count_inconsistente_y_duplicados(tmp_path: Path) -> None:
    # Arrange
    exe = _exe_completo_limpio(tmp_path)
    inventario = inv.inventariar_ejecutable(exe)
    inv_mismatch = dict(inventario)
    inv_mismatch["entry_count"] = inventario["entry_count"] + 5

    inv_dup = dict(inventario)
    inv_dup["entries"] = [*inventario["entries"], inventario["entries"][0]]
    inv_dup["entry_count"] = len(inv_dup["entries"])

    # Act
    _, rep_mis, cod_mis = rec.reconciliar(inv_mismatch, _entorno_limpio(), creado_en="2026-11-26T18:00:00Z")
    _, rep_dup, cod_dup = rec.reconciliar(inv_dup, _entorno_limpio(), creado_en="2026-11-26T18:00:00Z")

    # Assert
    assert cod_mis == 1
    assert rep_mis["gate_passed"] is False
    assert rep_mis["technical_inventory_complete"] is False
    assert cod_dup == 1
    assert rep_dup["gate_passed"] is False
    assert rep_dup["technical_inventory_complete"] is False


def test_f01_rechaza_inventario_sin_componentes_estructurales_obligatorios(tmp_path: Path) -> None:
    # Arrange — EXE sintético que solo tiene una hoja CSS pero omite PYZ y base_library.zip
    exe = _construir_carchive_exe(
        tmp_path / "incompleto.exe",
        [("sky_claw/app/gui/styles.css", b"body{}", "x", True)],
    )
    inventario = inv.inventariar_ejecutable(exe)

    # Act
    _, reporte, codigo = rec.reconciliar(inventario, _entorno_limpio(), creado_en="2026-11-26T18:00:00Z")

    # Assert
    assert codigo == 1
    assert reporte["gate_passed"] is False
    assert reporte["technical_inventory_complete"] is False


def test_f02_reconcilia_analysis_toc_y_detecta_discrepancias(tmp_path: Path) -> None:
    # Arrange — analysis_toc declara un binario que no está presente en el EXE
    exe = _exe_completo_limpio(tmp_path, incluir_mo2_bridge=False)
    inventario = inv.inventariar_ejecutable(exe)
    analysis_toc = {
        "pure": [("pydantic", "/venv/lib/site-packages/pydantic/__init__.py", "PYMODULE")],
        "binaries": [("orjson/orjson.cp311-win_amd64.pyd", "/venv/lib/site-packages/orjson/orjson.pyd", "BINARY")],
        "datas": [("archivo_faltante_del_toc.dat", "/tmp/faltante.dat", "DATA")],
    }

    # Act
    _, reporte, codigo = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        analysis_toc=analysis_toc,
        build_python_version="3.11.9",
        creado_en="2026-11-26T18:00:00Z",
    )

    # Assert
    assert codigo == 1
    assert reporte["gate_passed"] is False
    assert any(b.startswith("analysis_toc_missing_from_exe=") for b in reporte["blockers"])
    toc_rec = reporte["analysis_toc_reconciliation"]
    assert toc_rec["provided"] is True
    assert "archivo_faltante_del_toc.dat" in toc_rec["missing_from_exe"]


def test_f02_detecta_desajuste_entorno_python_vs_exe_y_deriva_version_del_artefacto(tmp_path: Path) -> None:
    # Arrange — el EXE declara python312 (cookie pyvers=312) pero el entorno de análisis es Python 3.11.9
    exe = _exe_completo_limpio(tmp_path)
    inventario = inv.inventariar_ejecutable(exe)
    inventario["exe"]["python_version_cookie"] = "3.12"
    inventario["exe"]["python_dll"] = "python312.dll"

    # Act
    sbom, reporte, codigo = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        build_python_version="3.11.9",
        creado_en="2026-11-26T18:00:00Z",
    )

    # Assert — debe fallar cerrado por desajuste de entorno y NO estampar 3.11.9 como versión de CPython del EXE
    assert codigo == 1
    assert reporte["gate_passed"] is False
    assert reporte["environment_mismatch"]
    pkg_py = next(p for p in sbom["packages"] if p["name"] == "cpython-runtime")
    assert pkg_py["versionInfo"] != "3.11.9"


def test_f02_verifica_hash_record_binario_sin_exigir_igualdad_en_bytecode(tmp_path: Path) -> None:
    # Arrange — orjson.pyd tiene hash RECORD que NO coincide con el binario empaquetado; pydantic solo es bytecode PYZ
    exe = _exe_completo_limpio(tmp_path)
    inventario = inv.inventariar_ejecutable(exe)
    entorno = _entorno_limpio()
    entorno[1] = rec.PaqueteEntorno(
        nombre="orjson",
        version="3.11.9",
        licencia_declarada="MPL-2.0 AND (Apache-2.0 OR MIT)",
        licencia_concluida="MPL-2.0 AND (Apache-2.0 OR MIT)",
        evidencia="METADATA dist-info",
        confianza="ALTA",
        procedencia="PyPI",
        estado_revision_juridica="VERIFICADO_DOCUMENTAL",
        archivos_record=("orjson/__init__.py", "orjson/orjson.cp311-win_amd64.pyd"),
        modulos_top_level=("orjson",),
        solo_build=False,
        record_hashes={
            "orjson/__init__.py": "0" * 64,  # fuente .py: NO debe compararse contra bytecode PYZ
            "orjson/orjson.cp311-win_amd64.pyd": "f" * 64,  # binario .pyd: SÍ debe coincidir y fallar aquí
        },
    )

    # Act
    _, reporte, codigo = rec.reconciliar(inventario, entorno, creado_en="2026-11-26T18:00:00Z")

    # Assert
    assert codigo == 1
    assert reporte["gate_passed"] is False
    mismatches = reporte["hash_mismatches"]
    assert any(m["name"] == "orjson/orjson.cp311-win_amd64.pyd" for m in mismatches)
    assert not any(m["name"] == "orjson" for m in mismatches)


def test_f03_separa_nativos_fuentes_por_familia_vendorizados_y_pendientes_en_spdx(tmp_path: Path) -> None:
    # Arrange — EXE con OpenSSL, SQLite, libffi, Tcl/Tk, MS runtime, 2 familias de fuentes, nicegui JS y activo IA
    pyz_bytes = _construir_pyz_bytes({"sky_claw": (1, b"pyc-s"), "pydantic": (1, b"pyc-p")})
    base_lib = _construir_zip_bytes([("json/__init__.pyc", b"j")])
    exe = _construir_carchive_exe(
        tmp_path / "componentes_f03.exe",
        [
            ("struct", b"boot-s", "m", True),
            ("PYZ-00.pyz", pyz_bytes, "z", False),
            ("base_library.zip", base_lib, "x", False),
            ("python311.dll", b"cpython", "b", True),
            ("libcrypto-3-x64.dll", b"openssl-crypto", "b", True),
            ("libssl-3-x64.dll", b"openssl-ssl", "b", True),
            ("sqlite3.dll", b"sqlite-bin", "b", True),
            ("libffi-8.dll", b"libffi-bin", "b", True),
            ("tcl86t.dll", b"tcl-bin", "b", True),
            ("VCRUNTIME140.dll", b"ms-vcrt", "b", True),
            ("sky_claw/app/gui/assets/fonts/cinzel-400.woff2", b"wOF2-c", "x", True),
            ("sky_claw/app/gui/assets/fonts/eb-garamond-400.woff2", b"wOF2-g", "x", True),
            ("nicegui/static/quasar.umd.prod.js", b"var q=1;", "x", True),
            ("sky_claw/app/gui/assets/dragon_hero_bg.jpg", b"\xff\xd8\xff-dragon", "x", False),
        ],
    )
    inventario = inv.inventariar_ejecutable(exe)

    # Act
    sbom, reporte, codigo = rec.reconciliar(inventario, _entorno_limpio(), creado_en="2026-11-26T18:00:00Z")

    # Assert — cada componente nativo, familia de fuente y vendorizado aparece separado en SPDX
    assert codigo == 1  # hay vendorizado sin licencia verificada (y cpython sin PE version)
    nombres_spdx = {p["name"] for p in sbom["packages"]}
    assert "cpython-runtime" in nombres_spdx
    assert "openssl-embedded" in nombres_spdx
    assert "sqlite-embedded" in nombres_spdx
    assert "libffi-embedded" in nombres_spdx
    assert "tcl-tk-embedded" in nombres_spdx
    assert "microsoft-windows-runtime" in nombres_spdx
    assert "sky-claw-font-cinzel" in nombres_spdx
    assert "sky-claw-font-eb-garamond" in nombres_spdx
    assert "nicegui-vendored-frontend-assets" in nombres_spdx
    assert any("dragon_hero_bg.jpg" in p["name"] for p in sbom["packages"])
    assert rec.validar_spdx_23(sbom) == []


def test_f04_no_copia_declared_a_concluded_y_normaliza_clasificadores_legacy() -> None:
    # Arrange & Act — clasificador ambiguo "BSD License" NO puede emitirse como expresión SPDX
    decl_amb, ev_amb, _ = rec._normalizar_licencia_metadata("", "", ["License :: OSI Approved :: BSD License"])
    decl_mit, _, _ = rec._normalizar_licencia_metadata("", "", ["License :: OSI Approved :: MIT License"])
    paquetes = rec.recolectar_entorno_actual()

    # Assert
    assert decl_amb == "NOASSERTION"
    assert "BSD License" in ev_amb
    assert decl_mit == "MIT"
    assert paquetes, "El entorno actual debe tener paquetes instalados"
    for pkg in paquetes:
        assert pkg.licencia_concluida == "NOASSERTION"
        assert pkg.estado_revision_juridica != "VERIFICADO"


def test_f05_validador_spdx_rechaza_relacion_huerfana_y_expresion_licencia_invalida(tmp_path: Path) -> None:
    # Arrange
    exe = _exe_completo_limpio(tmp_path)
    inventario = inv.inventariar_ejecutable(exe)
    sbom, _, _ = rec.reconciliar(inventario, _entorno_limpio(), creado_en="2026-11-26T18:00:00Z")
    sbom["packages"][0]["licenseDeclared"] = "BSD License"  # prosa inválida, no es expresión SPDX
    sbom["relationships"].append(
        {
            "spdxElementId": "SPDXRef-Package-SkyClawApp-Exe",
            "relationshipType": "CONTAINS",
            "relatedSpdxElement": "SPDXRef-Inexistente",
        }
    )

    # Act
    errores = rec.validar_spdx_23(sbom)

    # Assert
    assert any("licencia" in e.lower() or "spdx" in e.lower() for e in errores)
    assert any("SPDXRef-Inexistente" in e for e in errores)


def test_f06_aplica_max_pyz_toc_bytes_duplicados_y_offsets_en_pyz(tmp_path: Path) -> None:
    # Arrange 1 — PYZ con TOC que excede max_pyz_toc_bytes
    pyz_grande = _construir_pyz_bytes({f"mod_{i}": (0, b"x") for i in range(40)})
    exe_toc = _construir_carchive_exe(tmp_path / "pyz_toc_grande.exe", [("PYZ-00.pyz", pyz_grande, "z", False)])
    lim_toc = inv.LimitesDeExtraccion(max_pyz_toc_bytes=64)

    # Arrange 2 — PYZ con entrada duplicada antes de convertir a dict
    cuerpo = zlib.compress(b"abc")
    pyz_dup = _construir_pyz_desde_lista_toc(
        [("dup_mod", (0, 16, len(cuerpo))), ("DUP_MOD", (0, 16, len(cuerpo)))],
        cuerpo_datos=cuerpo,
    )
    exe_dup = _construir_carchive_exe(tmp_path / "pyz_dup.exe", [("PYZ-00.pyz", pyz_dup, "z", False)])

    # Arrange 3 — PYZ con offset fuera de rango
    pyz_bad_off = _construir_pyz_desde_lista_toc([("malo", (0, 999999, 10))], cuerpo_datos=cuerpo)
    exe_off = _construir_carchive_exe(tmp_path / "pyz_off.exe", [("PYZ-00.pyz", pyz_bad_off, "z", False)])

    # Act & Assert
    with pytest.raises(inv.InventarioError, match="TOC|PYZ|límite"):
        inv.inventariar_ejecutable(exe_toc, limites=lim_toc)
    with pytest.raises(inv.InventarioError, match="duplicad|colisi"):
        inv.inventariar_ejecutable(exe_dup)
    with pytest.raises(inv.InventarioError, match="offset|rango|PYZ"):
        inv.inventariar_ejecutable(exe_off)


def test_f06_rechaza_zlib_truncado_bytes_sobrantes_y_tamano_declarado_distinto(tmp_path: Path) -> None:
    # Arrange & Act & Assert 1 — flujo zlib truncado (sin checksum Adler-32 final)
    truncado = zlib.compress(b"payload-de-prueba")[:-4]
    with pytest.raises(inv.InventarioError, match="incompleto|truncado|eof|zlib"):
        inv._descomprimir_acotado(truncado, 1024, "truncado")

    # Arrange & Act & Assert 2 — bytes sobrantes tras el fin del flujo zlib
    sobrante = zlib.compress(b"payload-de-prueba") + b"BASURA"
    with pytest.raises(inv.InventarioError, match="sobrante|trailing|unused|zlib"):
        inv._descomprimir_acotado(sobrante, 1024, "sobrante")

    # Arrange & Act & Assert 3 — tamaño descomprimido declarado en TOC no coincide con extraído
    exe_len = _construir_carchive_exe(
        tmp_path / "len_distinto.exe",
        [("dato.txt", b"hola-mundo", "x", True)],
        forzar_uncompressed_len={"dato.txt": 999},
    )
    with pytest.raises(inv.InventarioError, match="tamaño|declarado|extraído"):
        inv.inventariar_ejecutable(exe_len)


def test_f06_aplica_max_entry_count_y_no_clasifica_prefijo_pyi_generico_como_bootloader(tmp_path: Path) -> None:
    # Arrange 1 — límite de cantidad de entradas
    exe = _exe_completo_limpio(tmp_path)
    lim_cnt = inv.LimitesDeExtraccion(max_entry_count=3)
    with pytest.raises(inv.InventarioError, match="entradas|límite|max_entry_count"):
        inv.inventariar_ejecutable(exe, limites=lim_cnt)

    # Arrange 2 — módulo de tercero cuyo nombre empieza con "pyi" NO es bootloader de PyInstaller
    cat, orig, _ = inv._clasificar_entrada_base("pyiceberg", "m", "CArchive")
    assert cat != inv.CategoriaComponente.PYINSTALLER_BOOTLOADER.value
    assert orig != inv.OrigenTecnico.PYINSTALLER_BOOTLOADER.value


def test_f06_no_reutiliza_informe_pass_obsoleto_tras_fallo_cli(tmp_path: Path) -> None:
    # Arrange — existe un informe PASS previo en disco y ahora la invocación CLI falla con entrada corrupta
    inv_roto = tmp_path / "roto.json"
    inv_roto.write_text("{json-invalido", encoding="utf-8")
    sbom_path = tmp_path / "sbom.spdx.json"
    rep_path = tmp_path / "reconciliation_report.json"
    sbom_path.write_text('{"stale": true}', encoding="utf-8")
    rep_path.write_text('{"gate_passed": true}', encoding="utf-8")

    # Act
    codigo = rec.main(
        [
            "--inventory",
            str(inv_roto),
            "--sbom-out",
            str(sbom_path),
            "--report-out",
            str(rep_path),
        ]
    )

    # Assert
    assert codigo == rec.EXIT_ERROR
    assert not rep_path.exists()
    assert not sbom_path.exists()


def test_f06_soporta_paquete_namespace_pep420_vacio_en_pyz(tmp_path: Path) -> None:
    # Arrange — en PyInstaller 6, PYZ_ITEM_NSPKG (ispkg=3) tiene mod_len=0 sin flujo zlib
    pyz_ns = _construir_pyz_desde_lista_toc([("google", (3, 16, 0))], cuerpo_datos=b"")
    exe_ns = _construir_carchive_exe(tmp_path / "ns_pep420.exe", [("PYZ-00.pyz", pyz_ns, "z", False)])

    # Act
    inventario = inv.inventariar_ejecutable(exe_ns)

    # Assert
    entrada_google = next(e for e in inventario["entries"] if e["name"] == "google")
    assert entrada_google["typecode"] == "pyz_pkg"
    assert entrada_google["extracted_bytes"] == 0


# ---------------------------------------------------------------------------
# 4. Pruebas adversariales Addendum R1 (F08, F09, F10)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ruta_maliciosa",
    [
        "../sky_claw/app.py",
        "./../sky_claw/app.py",
        "a/../../b.dll",
        "/etc/passwd",
        "\\Windows\\System32\\evil.dll",
        "C:\\Windows\\evil.dll",
        "D:/sky_claw/app.py",
        "\\\\servidor\\recurso\\evil.dll",
        "//servidor/recurso/evil.dll",
        "foo\\..\\bar.dll",
    ],
)
def test_f08_rechaza_rutas_inseguras_en_carchive_y_zip_antes_de_normalizar(tmp_path: Path, ruta_maliciosa: str) -> None:
    # Arrange — probar tanto en CArchive como en ZIP anidado
    exe_carch = _construir_carchive_exe(
        tmp_path / "malo_carchive.exe",
        [(ruta_maliciosa, b"payload", "x", False)],
    )
    zip_malo = _construir_zip_bytes([(ruta_maliciosa, b"payload")])
    exe_zip = _construir_carchive_exe(
        tmp_path / "malo_zip.exe",
        [("base_library.zip", zip_malo, "x", False)],
    )

    # Act & Assert
    with pytest.raises(inv.InventarioError, match="ruta|traversal|absoluta|unidad|UNC|inválid"):
        inv.inventariar_ejecutable(exe_carch)
    with pytest.raises(inv.InventarioError, match="ruta|traversal|absoluta|unidad|UNC|inválid"):
        inv.inventariar_ejecutable(exe_zip)


def test_f08_rechaza_colision_post_normalizacion_con_separadores_mixtos(tmp_path: Path) -> None:
    # Arrange — dos entradas distintas en bytes crudos que colisionan tras normalizar separadores
    exe_mix = _construir_carchive_exe(
        tmp_path / "colision_mixta.exe",
        [
            ("pkg\\sub/archivo.dll", b"aaa", "b", False),
            ("pkg/sub\\ARCHIVO.dll", b"bbb", "b", False),
        ],
    )

    # Act & Assert
    with pytest.raises(inv.InventarioError, match="duplicad|colisi"):
        inv.inventariar_ejecutable(exe_mix)


def test_f09_representa_skyclaw_bridge_y_frontera_mo2_in_process_en_inventario_y_sbom(tmp_path: Path) -> None:
    # Arrange
    exe = _exe_completo_limpio(tmp_path)
    inventario = inv.inventariar_ejecutable(exe)
    inventario["exe"]["python_version_binary"] = "3.11.9"

    # Act
    sbom, reporte, codigo = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        build_python_version="3.11.9",
        creado_en="2026-11-26T18:00:00Z",
    )

    # Assert — skyclaw_bridge aparece como componente identificable con frontera MO2 resuelta (PR-LIC-05)
    entrada_bridge = next(e for e in inventario["entries"] if "skyclaw_bridge/protocol.py" in e["name"])
    assert entrada_bridge["technical_origin"] == inv.OrigenTecnico.MO2_PLUGIN_IN_PROCESS.value
    assert entrada_bridge["redistribution_rights_status"] == inv.EstadoDerechosRedistribucion.PROPIO_GPL3.value

    pkg_mo2 = next((p for p in sbom["packages"] if p["name"] == "skyclaw-mo2-bridge-plugin"), None)
    assert pkg_mo2 is not None
    assert pkg_mo2["licenseConcluded"] == "NOASSERTION"
    assert "MO2" in pkg_mo2.get("comment", "")

    frontera = reporte["mo2_integration_boundary"]
    assert frontera["present"] is True
    assert frontera["boundary_type"] == "IN_PROCESS_MO2_PLUGIN"
    assert frontera["legal_review_status"] == "RESUELTO_POR_PROPIETARIO"
    assert frontera["compatibility_assessment"] == "NOASSERTION"
    assert not any(b.startswith("mo2_integration_boundary") for b in reporte["blockers"])
    assert codigo == 0
    assert rec.validar_spdx_23(sbom) == []


def test_f10_identidad_cpython_no_usa_sys_version_info_y_bloquea_version_exacta_ausente(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange — el intérprete inspector corre en 3.12.9 pero el artefacto y build son 3.11.9
    from typing import NamedTuple

    class _FakeVersionInfo(NamedTuple):
        major: int = 3
        minor: int = 12
        micro: int = 9
        releaselevel: str = "final"
        serial: int = 0

    monkeypatch.setattr(rec.sys, "version_info", _FakeVersionInfo())
    exe = _exe_completo_limpio(tmp_path)
    inventario = inv.inventariar_ejecutable(exe)
    inventario["exe"]["python_version_binary"] = "3.11.9"

    # Act 1 — con versión exacta de build vinculada (3.11.9) NO debe tomar 3.12.9 del inspector
    sbom_ok, rep_ok, _ = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        build_python_version="3.11.9",
        creado_en="2026-11-26T18:00:00Z",
    )
    pkg_py_ok = next(p for p in sbom_ok["packages"] if p["name"] == "cpython-runtime")
    assert pkg_py_ok["versionInfo"] == "3.11.9"
    assert rep_ok["cpython_version_uncertainty"] is False

    # Act 2 — sin versión exacta de build vinculada, debe informar incertidumbre y bloquear
    sbom_inc, rep_inc, cod_inc = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        creado_en="2026-11-26T18:00:00Z",
    )
    pkg_py_inc = next(p for p in sbom_inc["packages"] if p["name"] == "cpython-runtime")
    assert pkg_py_inc["versionInfo"] == "NOASSERTION"
    assert rep_inc["cpython_version_uncertainty"] is True
    assert cod_inc == 1
    assert any("cpython_version_unverified" in b for b in rep_inc["blockers"])


# ---------------------------------------------------------------------------
# 5. Pruebas adversariales R2 (F11, F12, F13)
# ---------------------------------------------------------------------------


def _construir_dll_python_con_pe_version(major: int, minor: int, micro: int) -> bytes:
    """Construye un bloque binario sintético con recurso PE VS_FIXEDFILEINFO estilo CPython Windows."""
    ms = (major << 16) | minor
    ls = ((micro * 1000 + 150) << 16) | 1013  # CPython final release encoding
    fixed_info = struct.pack("<IIII", 0xFEEF04BD, 0x00010000, ms, ls)
    return b"MZ" + b"\x00" * 64 + fixed_info + b"\x00" * 16


def test_f11_distingue_inventario_estructural_de_reconciliacion_de_procedencia_sin_analysis_toc(
    tmp_path: Path,
) -> None:
    # Arrange
    exe = _exe_completo_limpio(tmp_path, incluir_mo2_bridge=False)
    inventario = inv.inventariar_ejecutable(exe)

    # Act 1 — sin analysis_toc: inventario estructural OK, pero procedencia NO verificada
    _, rep_sin_toc, _ = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        creado_en="2026-11-26T18:00:00Z",
    )

    # Act 2 — con analysis_toc vacío: debe fallar cerrado (EMPTY_TOC)
    _, rep_toc_vacio, cod_toc_vacio = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        analysis_toc={"pure": [], "binaries": [], "datas": []},
        creado_en="2026-11-26T18:00:00Z",
    )

    # Act 3 — con analysis_toc válido coincidente: procedencia verificada
    _, rep_con_toc, _ = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        analysis_toc={
            "pure": [("pydantic", "/venv/pydantic/__init__.py", "PYMODULE")],
            "binaries": [("orjson/orjson.cp311-win_amd64.pyd", "/venv/orjson.pyd", "BINARY")],
        },
        creado_en="2026-11-26T18:00:00Z",
    )

    # Assert
    assert rep_sin_toc["structural_inventory_complete"] is True
    assert rep_sin_toc["provenance_reconciliation_verified"] is False
    assert rep_sin_toc["analysis_toc_reconciliation"]["status"] == "NOT_PROVIDED"

    assert cod_toc_vacio == 1
    assert rep_toc_vacio["provenance_reconciliation_verified"] is False
    assert rep_toc_vacio["analysis_toc_reconciliation"]["status"] == "EMPTY_TOC"

    assert rep_con_toc["provenance_reconciliation_verified"] is True
    assert rep_con_toc["analysis_toc_reconciliation"]["status"] == "VERIFIED"


def test_f12_no_certifica_patch_cpython_solo_por_build_python_version_sin_evidencia_en_artefacto(
    tmp_path: Path,
) -> None:
    # Arrange 1 — DLL sin VS_FIXEDFILEINFO: pasar --build-python-version=3.11.99 NO puede certificar patch
    exe_sin_pe = _exe_completo_limpio(tmp_path, incluir_mo2_bridge=False, incluir_pe_version_cpython=False)
    inv_sin_pe = inv.inventariar_ejecutable(exe_sin_pe)

    sbom_no_probado, rep_no_probado, cod_no_probado = rec.reconciliar(
        inv_sin_pe,
        _entorno_limpio(),
        build_python_version="3.11.99",
        creado_en="2026-11-26T18:00:00Z",
    )

    # Assert 1 — sin evidencia en el artefacto, rechaza certificar 3.11.99
    pkg_py_no = next(p for p in sbom_no_probado["packages"] if p["name"] == "cpython-runtime")
    assert pkg_py_no["versionInfo"] == "NOASSERTION"
    assert rep_no_probado["cpython_version_uncertainty"] is True
    assert cod_no_probado == 1
    assert any("cpython_version_unverified" in b for b in rep_no_probado["blockers"])

    # Arrange 2 — inventario con python_version_binary=3.11.9 verificada: certifica 3.11.9 y rechaza 3.11.99 por mismatch
    inv_con_pe = dict(inv_sin_pe)
    inv_con_pe["exe"] = dict(inv_sin_pe["exe"], python_version_binary="3.11.9")

    sbom_ok, rep_ok, cod_ok = rec.reconciliar(
        inv_con_pe,
        _entorno_limpio(),
        build_python_version="3.11.9",
        creado_en="2026-11-26T18:00:00Z",
    )
    pkg_py_ok = next(p for p in sbom_ok["packages"] if p["name"] == "cpython-runtime")
    assert pkg_py_ok["versionInfo"] == "3.11.9"
    assert rep_ok["cpython_version_uncertainty"] is False
    assert cod_ok == 0

    _, rep_patch_mal, cod_patch_mal = rec.reconciliar(
        inv_con_pe,
        _entorno_limpio(),
        build_python_version="3.11.99",
        creado_en="2026-11-26T18:00:00Z",
    )
    assert cod_patch_mal == 1
    assert rep_patch_mal["environment_mismatch"]


def test_f13_distingue_atribuciones_criptograficas_nominales_y_bytecode_en_cobertura_record(
    tmp_path: Path,
) -> None:
    # Arrange — 1 binario con SHA-256 RECORD verificado, 1 dato nominal sin hash, y módulos PYZ bytecode
    orjson_bytes = b"orjson-pyd-exact"
    orjson_sha = hashlib.sha256(orjson_bytes).hexdigest()
    pyz_bytes = _construir_pyz_bytes({"sky_claw": (1, b"s"), "pydantic": (1, b"p"), "orjson": (1, b"o")})
    base_lib = _construir_zip_bytes([("json/__init__.pyc", b"j")])
    exe = _construir_carchive_exe(
        tmp_path / "f13.exe",
        [
            ("PYZ-00.pyz", pyz_bytes, "z", False),
            ("base_library.zip", base_lib, "x", False),
            ("python311.dll", _construir_dll_python_con_pe_version(3, 11, 9), "b", True),
            ("orjson/orjson.cp311-win_amd64.pyd", orjson_bytes, "b", True),
            ("pydantic/dato_sin_hash.json", b"{}", "x", True),
        ],
    )
    inventario = inv.inventariar_ejecutable(exe)
    entorno = _entorno_limpio()
    entorno[1] = rec.PaqueteEntorno(
        nombre="orjson",
        version="3.11.9",
        licencia_declarada="MPL-2.0 AND (Apache-2.0 OR MIT)",
        licencia_concluida="MPL-2.0 AND (Apache-2.0 OR MIT)",
        evidencia="METADATA dist-info",
        confianza="ALTA",
        procedencia="PyPI",
        estado_revision_juridica="VERIFICADO_DOCUMENTAL",
        archivos_record=("orjson/__init__.py", "orjson/orjson.cp311-win_amd64.pyd"),
        modulos_top_level=("orjson",),
        solo_build=False,
        record_hashes={"orjson/orjson.cp311-win_amd64.pyd": orjson_sha},
    )

    # Act
    _, reporte, _ = rec.reconciliar(
        inventario,
        entorno,
        build_python_version="3.11.9",
        creado_en="2026-11-26T18:00:00Z",
    )

    # Assert — separación explícita y suma exacta de cobertura RECORD
    hv = reporte["hash_verification"]
    assert hv["verified_cryptographic_record_matches"] == 1
    assert hv["nominal_attributions_without_hash"] == 1
    assert "pydantic/dato_sin_hash.json" in hv["nominal_entries_sample"]
    assert hv["bytecode_transformed_not_hash_comparable"] == 2
    assert hv["total_attributed_entries"] == (
        hv["verified_cryptographic_record_matches"]
        + hv["nominal_attributions_without_hash"]
        + hv["bytecode_transformed_not_hash_comparable"]
        + len(hv["mismatches"])
    )


# ---------------------------------------------------------------------------
# 6. Pruebas adversariales R3 — Estabilización final (F14–F18)
# ---------------------------------------------------------------------------


def test_f14_rechaza_analysis_toc_malformado_sin_descartar_secciones_o_entradas(tmp_path: Path) -> None:
    # Arrange — secciones o entradas malformadas NO deben ignorarse silenciosamente
    exe = _exe_completo_limpio(tmp_path, incluir_mo2_bridge=False)
    inventario = inv.inventariar_ejecutable(exe)

    toc_seccion_mala: dict[str, Any] = {
        "pure": "esto-no-es-una-lista",
        "binaries": [("orjson/orjson.cp311-win_amd64.pyd", "/venv/orjson.pyd", "BINARY")],
    }
    toc_entrada_mala: dict[str, Any] = {
        "pure": [("pydantic", "/venv/pydantic/__init__.py", "PYMODULE"), 12345, ()],
    }

    # Act
    _, rep_sec, cod_sec = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        analysis_toc=toc_seccion_mala,
        creado_en="2026-11-26T18:00:00Z",
    )
    _, rep_ent, cod_ent = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        analysis_toc=toc_entrada_mala,
        creado_en="2026-11-26T18:00:00Z",
    )

    # Assert
    assert cod_sec == 1
    assert rep_sec["analysis_toc_reconciliation"]["status"] == "MALFORMED"
    assert rep_sec["provenance_reconciliation_verified"] is False
    assert rep_sec["structural_inventory_complete"] is False
    assert any(b.startswith("analysis_toc_malformed=") for b in rep_sec["blockers"])

    assert cod_ent == 1
    assert rep_ent["analysis_toc_reconciliation"]["status"] == "MALFORMED"
    assert rep_ent["provenance_reconciliation_verified"] is False
    assert any(b.startswith("analysis_toc_malformed=") for b in rep_ent["blockers"])


def test_f15_rechaza_falso_positivo_vs_fixedfileinfo_en_bytes_crudos_no_pe(tmp_path: Path) -> None:
    # Arrange — bloque sintético que contiene la firma 0xFEEF04BD pero NO es un PE con directorio de recursos real
    falso_dll = _construir_dll_python_con_pe_version(3, 11, 9)
    pyz_bytes = _construir_pyz_bytes({"sky_claw": (1, b"s"), "pydantic": (1, b"p")})
    base_lib = _construir_zip_bytes([("json/__init__.pyc", b"j")])
    exe = _construir_carchive_exe(
        tmp_path / "falso_pe.exe",
        [
            ("PYZ-00.pyz", pyz_bytes, "z", False),
            ("base_library.zip", base_lib, "x", False),
            ("python311.dll", falso_dll, "b", True),
        ],
    )

    # Act
    inventario = inv.inventariar_ejecutable(exe)
    sbom, reporte, codigo = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        build_python_version="3.11.9",
        creado_en="2026-11-26T18:00:00Z",
    )

    # Assert — la firma cruda fuera de recurso PE real NO debe aceptarse como versión verificada
    assert inventario["exe"]["python_version_binary"] == ""
    pkg_py = next(p for p in sbom["packages"] if p["name"] == "cpython-runtime")
    assert pkg_py["versionInfo"] == "NOASSERTION"
    assert reporte["cpython_version_uncertainty"] is True
    assert codigo == 1


def test_f16_no_clasifica_prefijo_sky_claw_dentro_de_zip_anidado_como_codigo_propio_mit(tmp_path: Path) -> None:
    # Arrange — un ZIP anidado contiene sky_claw/evil.py; no debe clasificarse como FIRST_PARTY_CODE/PROPIO_GPL3
    pyz_bytes = _construir_pyz_bytes({"sky_claw": (1, b"s")})
    base_lib_envenenado = _construir_zip_bytes(
        [
            ("json/__init__.pyc", b"j"),
            ("sky_claw/evil.py", b"print('infiltracion')"),
        ]
    )
    zip_tercero = _construir_zip_bytes([("sky_claw/app/gui/assets/fonts/cinzel-fake.woff2", b"fake")])
    exe = _construir_carchive_exe(
        tmp_path / "zip_prefijo_falso.exe",
        [
            ("PYZ-00.pyz", pyz_bytes, "z", False),
            ("base_library.zip", base_lib_envenenado, "x", False),
            ("tercero.zip", zip_tercero, "x", False),
        ],
    )

    # Act
    inventario = inv.inventariar_ejecutable(exe)
    _, reporte, codigo = rec.reconciliar(inventario, _entorno_limpio(), creado_en="2026-11-26T18:00:00Z")

    # Assert
    e_evil = next(e for e in inventario["entries"] if e["name"] == "sky_claw/evil.py")
    assert e_evil["component_category"] == inv.CategoriaComponente.UNIDENTIFIED.value
    assert e_evil["redistribution_rights_status"] != inv.EstadoDerechosRedistribucion.PROPIO_GPL3.value

    e_font_fake = next(
        e for e in inventario["entries"] if e["name"] == "sky_claw/app/gui/assets/fonts/cinzel-fake.woff2"
    )
    assert e_font_fake["component_category"] == inv.CategoriaComponente.UNIDENTIFIED.value
    assert codigo == 1
    assert any(u["name"] == "sky_claw/evil.py" for u in reporte["unidentified"])


def test_f17_detecta_mutacion_externa_durante_captura_de_copia_aislada(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange — simular que el EXE cambia en disco justo después de crear la copia aislada
    exe = _exe_completo_limpio(tmp_path, incluir_mo2_bridge=False)
    sha_original = inv.sha256_archivo

    def _sha_mutado(ruta: Path) -> tuple[str, int]:
        sha, tam = sha_original(ruta)
        return ("f" * 64 if sha != "f" * 64 else "e" * 64), tam

    monkeypatch.setattr(inv, "sha256_archivo", _sha_mutado)

    # Act & Assert
    with pytest.raises(inv.InventarioError, match="TOCTOU|cambió"):
        inv.inventariar_ejecutable(exe)


def test_f18_declara_modelo_de_confianza_explicito_para_marshal_y_copia_aislada(tmp_path: Path) -> None:
    # Arrange
    exe = _exe_completo_limpio(tmp_path, incluir_mo2_bridge=False)

    # Act
    inventario = inv.inventariar_ejecutable(exe)
    _, reporte, _ = rec.reconciliar(inventario, _entorno_limpio(), creado_en="2026-11-26T18:00:00Z")

    # Assert
    tm = inventario["trust_model"]
    assert tm["certified_scope"] == "controlled_first_party_builds_only"
    assert tm["analysis_mode"] == "isolated_snapshot_copy"
    assert "not_safe_for_untrusted" in tm["pyz_toc_deserializer"]
    assert reporte["trust_model"] == tm


# ---------------------------------------------------------------------------
# PR-LIC-05b: Conclusión de licencias desde licenses/third_party/manifest.json
# ---------------------------------------------------------------------------

_MANIFEST_REAL_PATH = Path(__file__).resolve().parents[1] / "licenses" / "third_party" / "manifest.json"


def _cargar_manifest_real() -> dict[str, Any]:
    return json.loads(_MANIFEST_REAL_PATH.read_text(encoding="utf-8"))


def test_lic05b_ancla_enumera_todos_los_componentes_pypi_del_manifest_real(tmp_path: Path) -> None:
    """Ancla que enumera el manifest real: todo pypi REQUIRES_NOTICE_PACKAGING o REMEDIATION_REQUIRED concluye sin incertidumbre."""
    manifest = _cargar_manifest_real()
    componentes_pypi = [
        c
        for c in manifest["components"]
        if c.get("type") == "pypi_package"
        and c.get("compliance_status") in {"REQUIRES_NOTICE_PACKAGING", "REMEDIATION_REQUIRED"}
    ]
    assert len(componentes_pypi) > 0

    modulos_pyz: dict[str, tuple[int, bytes]] = {"sky_claw": (1, b"sky-code")}
    paquetes_sinteticos: list[rec.PaqueteEntorno] = []
    esperados_remediacion: set[str] = set()

    for idx, comp in enumerate(componentes_pypi):
        nombre = rec._normalizar_pep503(str(comp["name"]))
        version = str(comp["version"])
        mod_alias = f"mod_manifest_{idx}"
        modulos_pyz[mod_alias] = (0, f"pkg-{nombre}".encode())
        paquetes_sinteticos.append(
            rec.PaqueteEntorno(
                nombre=nombre,
                version=version,
                licencia_declarada="NOASSERTION",
                licencia_concluida="NOASSERTION",
                evidencia="METADATA sin declaración de licencia",
                confianza="BAJA",
                procedencia="entorno-build-python",
                estado_revision_juridica="PENDIENTE_REVISION_HUMANA",
                archivos_record=(f"{mod_alias}.py",),
                modulos_top_level=(mod_alias,),
                solo_build=False,
                python_version="3.11.9",
            )
        )
        if comp.get("compliance_status") == "REMEDIATION_REQUIRED":
            esperados_remediacion.add(nombre)

    pyz_bytes = _construir_pyz_bytes(modulos_pyz)
    base_lib = _construir_zip_bytes([("json/__init__.pyc", b"j")])
    exe = _construir_carchive_exe(
        tmp_path / "ancla_manifest_real.exe",
        [
            ("PYZ-00.pyz", pyz_bytes, "z", False),
            ("base_library.zip", base_lib, "x", False),
        ],
    )
    inventario = inv.inventariar_ejecutable(exe)

    # Act
    sbom, reporte, _ = rec.reconciliar(
        inventario,
        paquetes_sinteticos,
        license_manifest=manifest,
        perfil_build="base",
        creado_en="2026-12-06T00:00:00Z",
    )

    # Assert — cero incertidumbres, licencia declarada conservada y concluida tomada del manifest
    assert reporte["license_uncertainties"] == []
    assert reporte["pending_human_legal_review"] == []
    assert rec.validar_spdx_23(sbom) == []

    spdx_por_nombre = {p["name"]: p for p in sbom["packages"]}
    for comp in componentes_pypi:
        nombre = rec._normalizar_pep503(str(comp["name"]))
        pkg_spdx = spdx_por_nombre[nombre]
        assert pkg_spdx["licenseDeclared"] == "NOASSERTION"
        assert pkg_spdx["licenseConcluded"] == comp["license_concluded"]
        assert "legal_review=VERIFICADO_DOCUMENTAL" in pkg_spdx["comment"]

    # REMEDIATION_REQUIRED debe quedar registrado en source_obligations_pending sin agregar blocker nuevo
    pendientes_fuente = {item["package"] for item in reporte["source_obligations_pending"]}
    assert pendientes_fuente == esperados_remediacion
    assert not any("source_obligations" in b for b in reporte["blockers"])


def test_lic05b_paquete_nuevo_sin_entrada_en_manifest_rompe_fail_closed(tmp_path: Path) -> None:
    """Fail-closed: un paquete redistribuido ausente del manifest genera incertidumbre aunque el resto pase."""
    manifest = _cargar_manifest_real()
    pyz_bytes = _construir_pyz_bytes({"sky_claw": (1, b"s"), "paquete_huerfano": (0, b"x")})
    base_lib = _construir_zip_bytes([("json/__init__.pyc", b"j")])
    exe = _construir_carchive_exe(
        tmp_path / "paquete_ausente.exe",
        [("PYZ-00.pyz", pyz_bytes, "z", False), ("base_library.zip", base_lib, "x", False)],
    )
    entorno = [
        rec.PaqueteEntorno(
            nombre="paquete-no-en-manifest",
            version="1.0.0",
            licencia_declarada="NOASSERTION",
            licencia_concluida="NOASSERTION",
            evidencia="METADATA vacía",
            confianza="BAJA",
            procedencia="entorno-build-python",
            estado_revision_juridica="PENDIENTE_REVISION_HUMANA",
            archivos_record=("paquete_huerfano.py",),
            modulos_top_level=("paquete_huerfano",),
        )
    ]

    _, reporte, codigo = rec.reconciliar(
        inv.inventariar_ejecutable(exe),
        entorno,
        license_manifest=manifest,
        creado_en="2026-12-06T00:00:00Z",
    )

    assert codigo == 1
    assert any(u["package"] == "paquete-no-en-manifest" for u in reporte["license_uncertainties"])


def test_lic05b_fail_closed_version_distinta_y_cobertura_pendiente(tmp_path: Path) -> None:
    """Fail-closed: versión distinta o document_coverage != FULL_TEXT_VERIFIED siguen generando incertidumbre."""
    manifest = json.loads(_MANIFEST_REAL_PATH.read_text(encoding="utf-8"))
    # Mutar un componente real en copia en memoria a PENDING_DOCUMENTARY_EVIDENCE
    for comp in manifest["components"]:
        if comp.get("component_id") == "pypi:pydantic@2.12.5":
            comp["document_coverage"] = "PENDING_DOCUMENTARY_EVIDENCE"
            break

    pyz_bytes = _construir_pyz_bytes(
        {
            "sky_claw": (1, b"s"),
            "pydantic": (1, b"p"),
            "aiofiles": (1, b"a"),
        }
    )
    base_lib = _construir_zip_bytes([("json/__init__.pyc", b"j")])
    exe = _construir_carchive_exe(
        tmp_path / "fail_closed_version_cobertura.exe",
        [("PYZ-00.pyz", pyz_bytes, "z", False), ("base_library.zip", base_lib, "x", False)],
    )
    entorno = [
        # pydantic@2.12.5 con document_coverage mutado a PENDING_DOCUMENTARY_EVIDENCE
        rec.PaqueteEntorno(
            nombre="pydantic",
            version="2.12.5",
            licencia_declarada="MIT",
            licencia_concluida="NOASSERTION",
            evidencia="METADATA:License",
            confianza="MEDIA",
            procedencia="entorno-build-python",
            estado_revision_juridica="PENDIENTE_REVISION_HUMANA",
            archivos_record=("pydantic/__init__.py",),
            modulos_top_level=("pydantic",),
        ),
        # aiofiles con versión distinta a la del manifest (24.1.0 -> 99.0.0)
        rec.PaqueteEntorno(
            nombre="aiofiles",
            version="99.0.0",
            licencia_declarada="Apache-2.0",
            licencia_concluida="NOASSERTION",
            evidencia="METADATA:License",
            confianza="MEDIA",
            procedencia="entorno-build-python",
            estado_revision_juridica="PENDIENTE_REVISION_HUMANA",
            archivos_record=("aiofiles/__init__.py",),
            modulos_top_level=("aiofiles",),
        ),
    ]

    _, reporte, codigo = rec.reconciliar(
        inv.inventariar_ejecutable(exe),
        entorno,
        license_manifest=manifest,
        creado_en="2026-12-06T00:00:00Z",
    )

    assert codigo == 1
    inciertos = {u["package"] for u in reporte["license_uncertainties"]}
    assert "pydantic" in inciertos
    assert "aiofiles" in inciertos


def test_lic05b_frontend_vendorizado_pasa_con_manifest_y_falla_con_plotly_o_cobertura_incompleta(
    tmp_path: Path,
) -> None:
    """Frontend vendorizado quita la incertidumbre solo si cobertura=FULL_TEXT_VERIFIED y sin archivos excluidos."""
    manifest = _cargar_manifest_real()
    pyz_bytes = _construir_pyz_bytes({"sky_claw": (1, b"s")})
    base_lib = _construir_zip_bytes([("json/__init__.pyc", b"j")])

    # Caso 1: activo permitido (quasar) + manifest completo => sin incertidumbre frontend
    exe_ok = _construir_carchive_exe(
        tmp_path / "frontend_ok.exe",
        [
            ("PYZ-00.pyz", pyz_bytes, "z", False),
            ("base_library.zip", base_lib, "x", False),
            ("nicegui/static/quasar.umd.prod.js", b"var q=1;", "x", True),
        ],
    )
    _, rep_ok, _ = rec.reconciliar(
        inv.inventariar_ejecutable(exe_ok),
        [],
        license_manifest=manifest,
        perfil_build="base",
        creado_en="2026-12-06T00:00:00Z",
    )
    assert not any(u["package"] == "nicegui-vendored-frontend-assets" for u in rep_ok["license_uncertainties"])

    # Caso 2: archivo bajo nicegui/elements/plotly/ => mantiene incertidumbre mencionando el archivo
    exe_plotly = _construir_carchive_exe(
        tmp_path / "frontend_plotly.exe",
        [
            ("PYZ-00.pyz", pyz_bytes, "z", False),
            ("base_library.zip", base_lib, "x", False),
            ("nicegui/static/quasar.umd.prod.js", b"var q=1;", "x", True),
            ("nicegui/elements/plotly/dist/plotly.min.js", b"var p=1;", "x", True),
        ],
    )
    _, rep_plotly, cod_plotly = rec.reconciliar(
        inv.inventariar_ejecutable(exe_plotly),
        [],
        license_manifest=manifest,
        perfil_build="base",
        creado_en="2026-12-06T00:00:00Z",
    )
    assert cod_plotly == 1
    inc_plotly = [u for u in rep_plotly["license_uncertainties"] if u["package"] == "nicegui-vendored-frontend-assets"]
    assert len(inc_plotly) == 1
    assert "nicegui/elements/plotly/dist/plotly.min.js" in inc_plotly[0]["reason"]

    # Caso 3: componente vendored no excluido con cobertura pendiente => mantiene incertidumbre mencionando componente
    manifest_incompleto = json.loads(_MANIFEST_REAL_PATH.read_text(encoding="utf-8"))
    for comp in manifest_incompleto["components"]:
        if comp.get("component_id") == "js:quasar":
            comp["document_coverage"] = "PENDING_DOCUMENTARY_EVIDENCE"
            break
    _, rep_cov, cod_cov = rec.reconciliar(
        inv.inventariar_ejecutable(exe_ok),
        [],
        license_manifest=manifest_incompleto,
        perfil_build="base",
        creado_en="2026-12-06T00:00:00Z",
    )
    assert cod_cov == 1
    inc_cov = [u for u in rep_cov["license_uncertainties"] if u["package"] == "nicegui-vendored-frontend-assets"]
    assert len(inc_cov) == 1
    assert "js:quasar" in inc_cov[0]["reason"]


def test_lic05b_cli_acepta_license_manifest_y_falla_cerrado_si_no_existe(tmp_path: Path) -> None:
    """CLI --license-manifest carga el manifest por defecto o explícito y limpia salidas si falta el archivo."""
    exe = _exe_completo_limpio(tmp_path, incluir_mo2_bridge=False)
    inv_path = tmp_path / "inventory.json"
    env_path = tmp_path / "env.json"
    sbom_path = tmp_path / "sbom.spdx.json"
    rep_path = tmp_path / "reconciliation_report.json"

    inventario = inv.inventariar_ejecutable(exe)
    inv.escribir_inventario(inventario, inv_path)
    entorno = _entorno_limpio()
    env_path.write_text(json.dumps([p.como_dict() for p in entorno]), encoding="utf-8")

    # Con manifest real explícito: pydantic@2.12.5 y httpx@0.28.1 se concluyen sin incertidumbre
    codigo_ok = rec.main(
        [
            "--inventory",
            str(inv_path),
            "--env-json",
            str(env_path),
            "--license-manifest",
            str(_MANIFEST_REAL_PATH),
            "--profile",
            "base",
            "--sbom-out",
            str(sbom_path),
            "--report-out",
            str(rep_path),
        ]
    )
    assert codigo_ok in (0, 1)
    reporte = json.loads(rep_path.read_text(encoding="utf-8"))
    assert reporte["license_uncertainties"] == []

    # Con manifest inexistente: EXIT_ERROR (2) y limpieza de salidas obsoletas (F06)
    codigo_err = rec.main(
        [
            "--inventory",
            str(inv_path),
            "--env-json",
            str(env_path),
            "--license-manifest",
            str(tmp_path / "inexistente.json"),
            "--sbom-out",
            str(sbom_path),
            "--report-out",
            str(rep_path),
        ]
    )
    assert codigo_err == rec.EXIT_ERROR
    assert not sbom_path.exists()
    assert not rep_path.exists()


def test_lic05b_p1_activo_frontend_no_inventariado_y_exclusion_en_static_fallan_cerrado(tmp_path: Path) -> None:
    """P1.1 + P2.1: un activo frontend desconocido o un componente excluido bajo nicegui/static/ mantienen incertidumbre."""
    manifest = _cargar_manifest_real()
    pyz_bytes = _construir_pyz_bytes({"sky_claw": (1, b"s")})
    base_lib = _construir_zip_bytes([("json/__init__.pyc", b"j")])

    # P1.1: activo frontend no mapeado en ningún componente del manifest
    exe_desconocido = _construir_carchive_exe(
        tmp_path / "frontend_desconocido.exe",
        [
            ("PYZ-00.pyz", pyz_bytes, "z", False),
            ("base_library.zip", base_lib, "x", False),
            ("nicegui/static/quasar.umd.prod.js", b"var q=1;", "x", True),
            ("nicegui/static/unknown_vendor_lib.min.js", b"var u=1;", "x", True),
        ],
    )
    _, rep_desc, cod_desc = rec.reconciliar(
        inv.inventariar_ejecutable(exe_desconocido),
        [],
        license_manifest=manifest,
        perfil_build="base",
        creado_en="2026-12-06T00:00:00Z",
    )
    assert cod_desc == 1
    assert rep_desc["gate_passed"] is False
    inc_desc = [u for u in rep_desc["license_uncertainties"] if u["package"] == "nicegui-vendored-frontend-assets"]
    assert len(inc_desc) == 1
    assert "nicegui/static/unknown_vendor_lib.min.js" in inc_desc[0]["reason"]

    # P2.1: marcar js:quasar como excluido mientras nicegui/static/quasar.umd.prod.js sigue en el EXE
    manifest_sin_quasar = json.loads(_MANIFEST_REAL_PATH.read_text(encoding="utf-8"))
    for comp in manifest_sin_quasar["components"]:
        if comp.get("component_id") == "js:quasar":
            comp["compliance_status"] = "NOT_REDISTRIBUTED_IN_EXECUTABLES"
            comp["excluded_from_executables"] = ["base", "native-parallax"]
            break
    exe_quasar = _construir_carchive_exe(
        tmp_path / "frontend_quasar_excluido.exe",
        [
            ("PYZ-00.pyz", pyz_bytes, "z", False),
            ("base_library.zip", base_lib, "x", False),
            ("nicegui/static/quasar.umd.prod.js", b"var q=1;", "x", True),
        ],
    )
    _, rep_q, cod_q = rec.reconciliar(
        inv.inventariar_ejecutable(exe_quasar),
        [],
        license_manifest=manifest_sin_quasar,
        perfil_build="base",
        creado_en="2026-12-06T00:00:00Z",
    )
    assert cod_q == 1
    assert rep_q["gate_passed"] is False
    inc_q = [u for u in rep_q["license_uncertainties"] if u["package"] == "nicegui-vendored-frontend-assets"]
    assert len(inc_q) == 1
    assert "nicegui/static/quasar.umd.prod.js" in inc_q[0]["reason"]


@pytest.mark.parametrize(
    "valor_invalido",
    [None, "", "None", "NONE", "NOASSERTION", "MIT AND NOASSERTION", "MIT OR NONE", "BSD License", "MIT AND", 123],
)
def test_lic05b_p1_license_concluded_null_o_invalido_en_manifest_falla_cerrado(
    tmp_path: Path,
    valor_invalido: Any,
) -> None:
    """P1.2 + M5: license_concluded null, no-string, sentinel o expresión SPDX inválida nunca se concluye."""
    manifest = json.loads(_MANIFEST_REAL_PATH.read_text(encoding="utf-8"))
    for comp in manifest["components"]:
        if comp.get("component_id") == "pypi:pydantic@2.12.5":
            comp["license_concluded"] = valor_invalido
            break

    pyz_bytes = _construir_pyz_bytes({"sky_claw": (1, b"s"), "pydantic": (1, b"p")})
    base_lib = _construir_zip_bytes([("json/__init__.pyc", b"j")])
    exe = _construir_carchive_exe(
        tmp_path / "lic_invalida.exe",
        [("PYZ-00.pyz", pyz_bytes, "z", False), ("base_library.zip", base_lib, "x", False)],
    )
    entorno = [
        rec.PaqueteEntorno(
            nombre="pydantic",
            version="2.12.5",
            licencia_declarada="MIT",
            licencia_concluida="NOASSERTION",
            evidencia="METADATA:License",
            confianza="MEDIA",
            procedencia="entorno-build-python",
            estado_revision_juridica="PENDIENTE_REVISION_HUMANA",
            archivos_record=("pydantic/__init__.py",),
            modulos_top_level=("pydantic",),
        )
    ]

    sbom, reporte, codigo = rec.reconciliar(
        inv.inventariar_ejecutable(exe),
        entorno,
        license_manifest=manifest,
        creado_en="2026-12-06T00:00:00Z",
    )

    assert codigo == 1
    assert reporte["gate_passed"] is False
    assert any(u["package"] == "pydantic" for u in reporte["license_uncertainties"])
    pkg_pyd = next(p for p in sbom["packages"] if p["name"] == "pydantic")
    assert pkg_pyd["licenseConcluded"] == "NOASSERTION"


def test_lic05b_activos_propios_nicegui_requieren_paquete_nicegui_verificado(tmp_path: Path) -> None:
    """Los activos propios de nicegui (nicegui.js) solo se eximen si el paquete nicegui está verificado en el manifest."""
    manifest = _cargar_manifest_real()
    ver_nicegui = next(
        str(c["version"])
        for c in manifest["components"]
        if c.get("type") == "pypi_package" and c.get("name") == "nicegui"
    )
    pyz_bytes = _construir_pyz_bytes({"sky_claw": (1, b"s"), "nicegui": (1, b"n")})
    base_lib = _construir_zip_bytes([("json/__init__.pyc", b"j")])
    exe = _construir_carchive_exe(
        tmp_path / "nicegui_propio.exe",
        [
            ("PYZ-00.pyz", pyz_bytes, "z", False),
            ("base_library.zip", base_lib, "x", False),
            ("nicegui/static/nicegui.js", b"console.log('ng');", "x", True),
        ],
    )
    inventario = inv.inventariar_ejecutable(exe)

    # Sin paquete nicegui verificado => falla cerrado
    _, rep_sin, cod_sin = rec.reconciliar(
        inventario,
        [],
        license_manifest=manifest,
        perfil_build="base",
        creado_en="2026-12-06T00:00:00Z",
    )
    assert cod_sin == 1
    inc_sin = [u for u in rep_sin["license_uncertainties"] if u["package"] == "nicegui-vendored-frontend-assets"]
    assert len(inc_sin) == 1
    assert "nicegui/static/nicegui.js" in inc_sin[0]["reason"]

    # Con paquete nicegui verificado en el manifest => pasa sin incertidumbre frontend
    entorno_ng = [
        rec.PaqueteEntorno(
            nombre="nicegui",
            version=ver_nicegui,
            licencia_declarada="MIT",
            licencia_concluida="NOASSERTION",
            evidencia="METADATA:License",
            confianza="MEDIA",
            procedencia="entorno-build-python",
            estado_revision_juridica="PENDIENTE_REVISION_HUMANA",
            archivos_record=("nicegui/__init__.py", "nicegui/static/nicegui.js"),
            modulos_top_level=("nicegui",),
        )
    ]
    _, rep_con, _ = rec.reconciliar(
        inventario,
        entorno_ng,
        license_manifest=manifest,
        perfil_build="base",
        creado_en="2026-12-06T00:00:00Z",
    )
    assert rep_con["license_uncertainties"] == []


def test_lic06_sbom_emite_gpl3_or_later_y_gpl3_only_en_binario_combinado(tmp_path: Path) -> None:
    """PR-LIC-06: código propio usa PROPIO_GPL3 / GPL-3.0-or-later, y el EXE combinado con auto_parallax_regla concluye GPL-3.0-only."""
    manifest = _cargar_manifest_real()

    # Caso 1: sin auto_parallax_regla.py => licenseDeclared y licenseConcluded = GPL-3.0-or-later
    exe_puro = _exe_completo_limpio(tmp_path, incluir_mo2_bridge=True)
    inv_puro = inv.inventariar_ejecutable(exe_puro)
    e_bridge = next(e for e in inv_puro["entries"] if "skyclaw_bridge" in e["name"])
    assert e_bridge["redistribution_rights_status"] == inv.EstadoDerechosRedistribucion.PROPIO_GPL3.value

    sbom_puro, rep_puro, _ = rec.reconciliar(
        inv_puro,
        _entorno_limpio(),
        license_manifest=manifest,
        creado_en="2026-12-06T00:00:00Z",
    )
    assert rep_puro["license_uncertainties"] == []
    pkg_exe_puro = next(p for p in sbom_puro["packages"] if p["SPDXID"] == "SPDXRef-Package-SkyClawApp-Exe")
    assert pkg_exe_puro["licenseDeclared"] == "GPL-3.0-or-later"
    assert pkg_exe_puro["licenseConcluded"] == "GPL-3.0-or-later"
    pkg_mo2 = next(p for p in sbom_puro["packages"] if p["SPDXID"] == "SPDXRef-Package-SkyClaw-MO2-Bridge")
    assert pkg_mo2["licenseDeclared"] == "GPL-3.0-or-later"

    # Caso 2: con auto_parallax_regla.py (GPL-3.0-only) => binario combinado concluye GPL-3.0-only
    pyz_comb = _construir_pyz_bytes(
        {
            "sky_claw": (1, b"sky-code"),
            "sky_claw.local.assets.auto_parallax_regla": (0, b"gpl3-only"),
            "pydantic": (1, b"pyd-code"),
        }
    )
    base_lib = _construir_zip_bytes([("json/__init__.pyc", b"j")])
    exe_comb = _construir_carchive_exe(
        tmp_path / "combinado.exe",
        [
            ("PYZ-00.pyz", pyz_comb, "z", False),
            ("base_library.zip", base_lib, "x", False),
        ],
    )
    sbom_comb, rep_comb, _ = rec.reconciliar(
        inv.inventariar_ejecutable(exe_comb),
        _entorno_limpio(),
        license_manifest=manifest,
        creado_en="2026-12-06T00:00:00Z",
    )
    assert rep_comb["license_uncertainties"] == []
    pkg_exe_comb = next(p for p in sbom_comb["packages"] if p["SPDXID"] == "SPDXRef-Package-SkyClawApp-Exe")
    # La declaración del binario combinado coincide con la de pyproject.toml (misma expresión SPDX).
    assert pkg_exe_comb["licenseDeclared"] == "GPL-3.0-or-later AND GPL-3.0-only"
    assert pkg_exe_comb["licenseConcluded"] == "GPL-3.0-only"
    assert "sky_claw.local.assets.auto_parallax_regla" in pkg_exe_comb.get("comment", "")

    # Caso 3: con atribución ambigua => licenseConcluded del EXE debe ser NOASSERTION
    entorno_ambiguo = [
        *_entorno_limpio(),
        rec.PaqueteEntorno(
            nombre="pydantic-duplicado",
            version="1.0.0",
            licencia_declarada="MIT",
            licencia_concluida="MIT",
            evidencia="METADATA",
            confianza="ALTA",
            procedencia="PyPI",
            estado_revision_juridica="VERIFICADO_DOCUMENTAL",
            archivos_record=("pydantic/__init__.py",),
            modulos_top_level=("pydantic",),
        ),
    ]
    sbom_amb, rep_amb, cod_amb = rec.reconciliar(
        inv_puro,
        entorno_ambiguo,
        license_manifest=manifest,
        creado_en="2026-12-06T00:00:00Z",
    )
    assert cod_amb == 1
    assert rep_amb["ambiguous_attributions"]
    pkg_exe_amb = next(p for p in sbom_amb["packages"] if p["SPDXID"] == "SPDXRef-Package-SkyClawApp-Exe")
    assert pkg_exe_amb["licenseConcluded"] == "NOASSERTION"


def test_lic05_emblema_draconato_declarado_por_el_propietario_pasa_gate_sbom(tmp_path: Path) -> None:
    """El emblema de la marca (generado con IA por el propietario) entra al .exe con la misma receta que el hero."""
    # Arrange
    exe = _construir_carchive_exe(
        tmp_path / "SkyClawApp_emblema.exe",
        [
            ("struct", b"boot-struct", "m", True),
            ("pyimod01_archive", b"boot-archive", "m", True),
            ("sky_claw/__main__", b"entry-script", "s", True),
            ("PYZ-00.pyz", _construir_pyz_bytes({"sky_claw": (1, b"pyc-skyclaw")}), "z", False),
            ("base_library.zip", _construir_zip_bytes([("encodings/__init__.pyc", b"stdlib-enc")]), "x", False),
            ("python311.dll", _construir_dll_python_con_pe_version(3, 11, 9), "b", True),
            ("sky_claw/app/gui/styles.css", b"body{}", "x", True),
            ("sky_claw/app/gui/assets/emblema_draconato.webp", b"RIFF-emblema-WEBP", "x", False),
            ("sky_claw/app/security/security_policy.yaml", b"domains: []", "x", True),
        ],
    )
    inventario = inv.inventariar_ejecutable(exe)
    inventario["exe"]["python_version_binary"] = "3.11.9"

    # Act
    sbom, reporte, codigo = rec.reconciliar(
        inventario,
        _entorno_limpio(),
        build_python_version="3.11.9",
        creado_en="2026-12-12T18:00:00Z",
    )

    # Assert
    entradas_por_nombre = {e["name"]: e for e in inventario["entries"]}
    assert entradas_por_nombre["sky_claw/app/gui/assets/emblema_draconato.webp"]["redistribution_rights_status"] == (
        "OWNER_DECLARED_AI_ORIGIN"
    )
    assert not any("emblema_draconato" in b for b in reporte["blockers"]), reporte["blockers"]
    assert codigo == 0, reporte
    assert rec.validar_spdx_23(sbom) == []
    emblema = next(p for p in sbom["packages"] if p["name"] == "sky_claw/app/gui/assets/emblema_draconato.webp")
    assert "Grok Imagine" not in emblema["comment"]
    assert "owner-generated" in emblema["comment"]
    assert "OWNER_DECLARED_AI_ORIGIN" in emblema["comment"]
    assert emblema["licenseDeclared"] == emblema["licenseConcluded"] == "NOASSERTION"


def test_todo_activo_grafico_del_gui_tiene_origen_declarado() -> None:
    """La declaración de origen sólo protege la redistribución si TODOS los activos gráficos participan.

    Se enumeran el directorio real, las declaraciones del propietario, los SVG y el código de voz.
    Una imagen sin su origen y su entrada en THIRD_PARTY_NOTICES.md rompe antes del gate del .exe.
    Las fuentes OFL viven en ``assets/fonts`` con su propia receta y quedan fuera.
    """
    # Arrange
    raiz = Path(__file__).resolve().parent.parent
    assets_dir = raiz / "sky_claw" / "app" / "gui" / "assets"
    avisos = (raiz / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")

    # Act
    archivos = {f"sky_claw/app/gui/assets/{p.name}" for p in assets_dir.iterdir() if p.is_file()}

    # Assert
    declarados_por_el_propietario = {
        "sky_claw/app/gui/assets/dragon_hero_bg.jpg",
        "sky_claw/app/gui/assets/emblema_draconato.webp",
        "sky_claw/app/gui/assets/sky_claw.ico",
    }
    dibujos_del_tema = {
        "sky_claw/app/gui/assets/dragon_hielo.svg",
        "sky_claw/app/gui/assets/esquina.svg",
        "sky_claw/app/gui/assets/medallas.svg",
    }
    codigo_de_voz = {
        "sky_claw/app/gui/assets/voz.js",
        "sky_claw/app/gui/assets/PrepararVoz.ps1",
    }
    assert declarados_por_el_propietario == inv._ACTIVOS_IA_DECLARADOS_PROPIETARIO
    assert archivos == declarados_por_el_propietario | dibujos_del_tema | codigo_de_voz
    for ruta in dibujos_del_tema:
        assert inv._clasificar_entrada_base(ruta, "x", "CArchive") == (
            "FIRST_PARTY_ASSET",
            "REPO_PROPIO",
            "PROPIO_GPL3",
        )
    for ruta in codigo_de_voz:
        assert inv._clasificar_entrada_base(ruta, "x", "CArchive") == (
            "FIRST_PARTY_CODE",
            "REPO_PROPIO",
            "PROPIO_GPL3",
        )
    for ruta in archivos:
        assert f"`{ruta}`" in avisos, f"{ruta} sin su decisión registrada en THIRD_PARTY_NOTICES.md"


# ---------------------------------------------------------------------------
# P1-D: el mapa de rutas del reconciliador y el manifest describen el mismo frontend
# ---------------------------------------------------------------------------

_RAIZ_REPO = Path(__file__).resolve().parent.parent
_EXTENSIONES_FRONTEND = {".js", ".css", ".woff", ".woff2", ".ttf", ".svg", ".map", ".html"}


def _componentes_frontend_del_manifest() -> list[dict[str, Any]]:
    manifest = json.loads((_RAIZ_REPO / "licenses" / "third_party" / "manifest.json").read_text(encoding="utf-8"))
    return [c for c in manifest["components"] if c.get("type") == "vendored_frontend_asset"]


def test_el_mapa_de_rutas_frontend_coincide_por_igualdad_con_el_manifest() -> None:
    """Propiedad: *el gate SBOM sólo cubre el frontend si TODO componente del manifest tiene rutas*.

    P1-D retiró ``js:sass``/``js:immutable`` y agregó ``js:uplot`` al manifest; el mapa quedó atrás y el
    EXE con ``nicegui/elements/uplot/`` habría fallado cerrado recién en el release. Igualdad, no inclusión.
    """
    esperados = {str(c["component_id"]) for c in _componentes_frontend_del_manifest()}
    assert set(rec._MAPA_RUTAS_FRONTEND_VENDORIZADO) == esperados


def test_todo_el_frontend_de_la_nicegui_fijada_queda_cubierto_por_el_manifest() -> None:
    """Simula el reconciliador real sobre los archivos que la ``nicegui`` instalada redistribuye en el EXE.

    Se enumeran todos los archivos que ``inventario_ejecutable`` clasifica como frontend vendorizado
    (mismas extensiones, bajo ``nicegui/``), salvo el subárbol de plotly que ``sky_claw.spec`` excluye.
    """
    import re
    from importlib import metadata

    nicegui = pytest.importorskip("nicegui")
    lock = (_RAIZ_REPO / "requirements.lock").read_text(encoding="utf-8")
    fijada = re.search(r"(?m)^nicegui==(\S+)", lock)
    assert fijada is not None
    if metadata.version("nicegui") != fijada.group(1):
        motivo = (
            f"nicegui instalada {metadata.version('nicegui')} != fijada {fijada.group(1)}: no es el frontend del EXE"
        )
        # Misma convención que el oráculo PKG-02B de test_third_party_notices_invariant.py: en modo certificante el
        # desfase es un fallo, nunca un skip silencioso.
        if os.environ.get("SKYCLAW_CERTIFY_NICEGUI_MATCH") == "1":
            pytest.fail(f"Modo certificante activo: {motivo}")
        pytest.skip(motivo)

    base = Path(nicegui.__file__).resolve().parent
    activos = [
        {"name": "nicegui/" + ruta.relative_to(base).as_posix()}
        for ruta in sorted(base.rglob("*"))
        if ruta.is_file() and ruta.suffix.lower() in _EXTENSIONES_FRONTEND
    ]
    activos = [a for a in activos if not a["name"].casefold().startswith("nicegui/elements/plotly/")]
    assert activos

    motivo = rec._evaluar_frontend_vendorizado(
        activos,
        _componentes_frontend_del_manifest(),
        perfil_build="base",
        tiene_manifest=True,
        nicegui_verificado=True,
    )
    assert motivo is None
