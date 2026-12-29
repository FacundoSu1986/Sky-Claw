"""Invariantes de atribuciones de terceros, integridad documental y exportación CLI (PR-LIC-01 R1)."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from tests._spec_datas import leer_datas_del_spec, materializar_datas_en_bundle

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPO_ROOT / "licenses" / "third_party" / "manifest.json"
NOTICES_PATH = REPO_ROOT / "THIRD_PARTY_NOTICES.md"
FONTS_OFL_PATH = REPO_ROOT / "sky_claw" / "app" / "gui" / "assets" / "fonts" / "OFL.txt"
SPEC_PATH = REPO_ROOT / "sky_claw.spec"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

#: Documentos que ``--export-licenses`` exige en todo paquete exportado (igualdad literal).
#: ``LICENSE`` es el texto GPLv3 que §4/§6 obligan a entregar junto al ejecutable.
_DOCUMENTOS_LEGALES_OBLIGATORIOS_ESPERADOS = frozenset(
    {
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "sky_claw/app/gui/assets/fonts/OFL.txt",
    }
)

#: Entradas de ``datas`` de ``sky_claw.spec`` cuyo destino es ``sky_claw/legal`` (igualdad literal).
_DATAS_LEGALES_ESPERADAS_SPEC = frozenset(
    {
        ("LICENSE", "sky_claw/legal"),
        ("THIRD_PARTY_NOTICES.md", "sky_claw/legal"),
        ("licenses/third_party", "sky_claw/legal/licenses/third_party"),
    }
)

#: Expresiones compuestas exactas (AND/OR) verificadas por bytes primarios (L01-04 / L01-11).
_EXPRESIONES_COMPUESTAS_EXACTAS: dict[str, str] = {
    "aiohttp": "Apache-2.0 AND MIT",
    "meteorjson": "MPL-2.0 AND (Apache-2.0 OR MIT)",
    "grpcio": "Apache-2.0 AND BSD-3-Clause AND MPL-2.0",
    "prometheus-client": "Apache-2.0 AND BSD-2-Clause",
    "backports-zstd": "PSF-2.0 AND BSD-3-Clause",
    "pycryptodomex": "Public-Domain AND BSD-2-Clause",
    "docutils": "Public-Domain AND BSD-2-Clause AND BSD-0-Clause AND PSF-2.0",
    "numpy": "BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 AND Apache-2.0",
}

#: Las 17 entradas frontend vendorizadas de NiceGUI 4.2.0 que deben estar registradas individualmente (L01-09).
#: P1-D: nicegui 4.x retiró ``sass`` e ``immutable`` de ``nicegui/static`` y sumó ``uplot`` (elements/uplot).
_FRONTEND_VENDORIZADO_ESPERADO: frozenset[str] = frozenset(
    {
        "js:quasar",
        "js:vue",
        "js:socket.io-client",
        "js:dompurify",
        "js:leaflet",
        "js:threejs",
        "js:sortablejs",
        "js:xterm",
        "js:tailwindcss",
        "js:unocss",
        "js:mermaid",
        "js:codemirror",
        "js:echarts",
        "js:plotly",
        "js:ag-grid-community",
        "js:uplot",
        "font:nicegui-roboto-material",
    }
)


def _sha256_archivo(ruta: Path) -> str:
    return hashlib.sha256(ruta.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _parsear_paquetes_lock(ruta_lock: Path) -> dict[str, str]:
    paquetes: dict[str, str] = {}
    for linea in ruta_lock.read_text(encoding="utf-8").splitlines():
        limpia = linea.strip()
        if not limpia or limpia.startswith("#"):
            continue
        m = re.match(r"^([A-Za-z0-9_.-]+)==([^ ;\\\s]+)", limpia)
        if m:
            nombre = m.group(1).lower().replace("_", "-")
            paquetes[nombre] = m.group(2)
    return paquetes


def _cargar_manifiesto() -> dict[str, Any]:
    assert MANIFEST_PATH.is_file(), f"Falta el manifiesto de licencias: {MANIFEST_PATH}"
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def validar_manifiesto_contra_inventario_efectivo(
    manifiesto: dict[str, Any],
    paquetes_efectivamente_redistribuidos: set[str],
) -> list[str]:
    """Valida que ningún paquete efectivamente redistribuido figure como excluido ni falte en el manifiesto."""
    errores: list[str] = []
    registrados = {c["name"] for c in manifiesto["components"] if c["type"] == "pypi_package"}
    excluidos = set(manifiesto["verified_not_redistributed_pypi"])
    mal_excluidos = paquetes_efectivamente_redistribuidos & excluidos
    if mal_excluidos:
        errores.append(f"Paquetes efectivamente redistribuidos marcados como excluidos: {sorted(mal_excluidos)}")
    faltantes = paquetes_efectivamente_redistribuidos - registrados
    if faltantes:
        errores.append(f"Paquetes efectivamente redistribuidos ausentes del manifiesto: {sorted(faltantes)}")
    return errores


# ── 1. Integridad del manifiesto, textos verbatim y cobertura vendorizada ────


def test_manifiesto_terceros_tiene_esquema_y_hashes_validos() -> None:
    """Cada archivo listado en manifest.json existe, es ruta autorizada y coincide byte a byte en SHA-256."""
    from sky_claw.__main__ import _DOCUMENTOS_LEGALES_OBLIGATORIOS, _validar_ruta_relativa_manifiesto

    manifiesto = _cargar_manifiesto()
    assert manifiesto["schema_version"] == 1
    documentos = manifiesto["documents"]
    assert isinstance(documentos, list) and len(documentos) > 0

    rutas_vistas_norm: set[str] = set()
    rutas_exactas: set[str] = set()
    for doc in documentos:
        rel = doc["path"]
        assert _validar_ruta_relativa_manifiesto(rel) is not None, f"Ruta rechazada: {rel!r}"
        clave_norm = rel.casefold()
        assert clave_norm not in rutas_vistas_norm, f"Colisión case-insensitive en manifest.json: {rel}"
        rutas_vistas_norm.add(clave_norm)
        rutas_exactas.add(rel)
        assert _SHA256_RE.fullmatch(doc["sha256"]), f"SHA-256 malformado para {rel}: {doc['sha256']!r}"
        ruta_real = REPO_ROOT / rel
        assert ruta_real.is_file(), f"Documento faltante en el repo: {rel}"
        datos = ruta_real.read_bytes().replace(b"\r\n", b"\n")
        assert len(datos) > 0, f"Documento vacío: {rel}"
        assert len(datos) == doc["bytes"], f"Tamaño distinto para {rel}"
        assert hashlib.sha256(datos).hexdigest() == doc["sha256"], f"Hash alterado para {rel}"

    # Documentos obligatorios presentes: se enumeran desde el contrato del export, no a mano.
    faltantes_obligatorios = _DOCUMENTOS_LEGALES_OBLIGATORIOS - rutas_exactas
    assert not faltantes_obligatorios, f"Obligatorios ausentes del manifiesto: {sorted(faltantes_obligatorios)}"

    # No debe haber archivos huérfanos bajo licenses/third_party/texts/
    textos_en_disco = {
        p.relative_to(REPO_ROOT).as_posix()
        for p in (REPO_ROOT / "licenses" / "third_party" / "texts").rglob("*")
        if p.is_file()
    }
    textos_en_manifiesto = {r for r in rutas_exactas if r.startswith("licenses/third_party/texts/")}
    assert textos_en_disco == textos_en_manifiesto, (
        f"Desajuste entre disco y manifiesto: extra={textos_en_disco - textos_en_manifiesto}, "
        f"faltantes={textos_en_manifiesto - textos_en_disco}"
    )


def test_documentos_legales_obligatorios_del_export_congelados_por_igualdad() -> None:
    """El export exige LICENSE, NOTICES y OFL: agregar o quitar uno obliga a actualizar esta ancla."""
    from sky_claw.__main__ import _DOCUMENTOS_LEGALES_OBLIGATORIOS

    assert _DOCUMENTOS_LEGALES_OBLIGATORIOS == _DOCUMENTOS_LEGALES_OBLIGATORIOS_ESPERADOS


def test_license_del_manifiesto_es_el_license_gpl3_del_repo() -> None:
    """El documento ``LICENSE`` que viaja y se exporta es exactamente el LICENSE GPLv3 de la raíz del repo."""
    documentos = {doc["path"]: doc for doc in _cargar_manifiesto()["documents"]}
    assert "LICENSE" in documentos, "manifest.json no lista LICENSE: el ejecutable saldría sin el texto GPLv3"
    datos = (REPO_ROOT / "LICENSE").read_bytes().replace(b"\r\n", b"\n")
    assert datos.startswith(b"                    GNU GENERAL PUBLIC LICENSE\n                       Version 3,")
    assert documentos["LICENSE"]["sha256"] == hashlib.sha256(datos).hexdigest()
    assert documentos["LICENSE"]["bytes"] == len(datos)


def test_cobertura_efectiva_locks_expresiones_exactas_y_vendorizados() -> None:
    """Valida cobertura contra locks, expresiones AND/OR exactas, CPython Doc/license.rst y 17 frontend vendorizados."""
    manifiesto = _cargar_manifiesto()
    lock_np = _parsear_paquetes_lock(REPO_ROOT / "requirements-native-parallax.lock")
    lock_base = _parsear_paquetes_lock(REPO_ROOT / "requirements.lock")
    assert set(lock_base).issubset(set(lock_np))

    componentes = {c["name"]: c for c in manifiesto["components"] if c["type"] == "pypi_package"}
    excluidos = set(manifiesto["verified_not_redistributed_pypi"])

    assert set(lock_np) == set(componentes) | excluidos
    assert not (set(componentes) & excluidos)

    rutas_docs = {d["path"] for d in manifiesto["documents"]}
    for nombre, comp in componentes.items():
        assert comp["version"] == lock_np[nombre], f"Versión desactualizada para {nombre}"
        assert comp["license_documents"], f"{nombre} no referencia ningún documento de licencia"
        for doc_rel in comp["license_documents"]:
            assert doc_rel in rutas_docs, f"{nombre} apunta a documento inexistente: {doc_rel}"

    # Expresiones compuestas AND/OR exactas (mutar AND -> OR debe fallar)
    for nombre, expr_exacta in _EXPRESIONES_COMPUESTAS_EXACTAS.items():
        assert componentes[nombre]["license_concluded"] == expr_exacta, (
            f"Expresión compuesta alterada para {nombre}: {componentes[nombre]['license_concluded']!r} != {expr_exacta!r}"
        )

    assert componentes["cffi"]["license_concluded"] == "MIT-0"
    assert componentes["h11"]["license_concluded"] == "MIT"
    assert componentes["rarfile"]["license_concluded"] == "ISC"
    for mpl_pkg in ("bidict", "certifi", "grpcio", "meteorjson"):
        assert componentes[mpl_pkg]["source_obligation"] == "YES_MPL_2_0_SEC_3_2"
    for lgpl_pkg in ("py7zr", "inflate64", "multivolumefile", "pybcj", "pyppmd"):
        assert componentes[lgpl_pkg]["license_concluded"] == "LGPL-2.1-or-later"
        assert componentes[lgpl_pkg]["source_obligation"] == "YES_LGPL_2_1_SEC_6"

    # L01-09: CPython incluye tanto LICENSE como Doc/license.rst
    nativos = {c["component_id"]: c for c in manifiesto["components"] if c["type"] == "native_component"}
    assert len(nativos["native:cpython-runtime"]["license_documents"]) >= 2

    # L01-09 / L01-13: 17 bibliotecas y fuentes frontend vendorizadas de NiceGUI registradas individualmente
    vendorizados = {c["component_id"]: c for c in manifiesto["components"] if c["type"] == "vendored_frontend_asset"}
    assert set(vendorizados) == _FRONTEND_VENDORIZADO_ESPERADO
    for vid, vcomp in vendorizados.items():
        assert vcomp["document_coverage"] in ("FULL_TEXT_VERIFIED", "PENDING_DOCUMENTARY_EVIDENCE")
        assert vcomp["license_documents"], f"Biblioteca frontend sin documento legal: {vid}"
        for doc_rel in vcomp["license_documents"]:
            assert doc_rel in rutas_docs, f"{vid} apunta a documento inexistente: {doc_rel}"


def test_frontend_full_text_verified_incluye_texto_integro_no_solo_banner() -> None:
    """L01-13 (M9): cada componente frontend FULL_TEXT_VERIFIED debe referenciar texto legal íntegro, no solo un banner."""
    manifiesto = _cargar_manifiesto()
    marcas_texto_integro = (
        "Permission is hereby granted",
        "Redistribution and use in source and binary forms",
        "Apache License",
    )
    verificados = [
        c
        for c in manifiesto["components"]
        if c["type"] == "vendored_frontend_asset" and c.get("document_coverage") == "FULL_TEXT_VERIFIED"
    ]
    assert len(verificados) >= 9
    for comp in verificados:
        tiene_texto_integro = False
        for doc_rel in comp["license_documents"]:
            if "nicegui_vendored_frontend_notices" in doc_rel:
                continue  # El índice de banners no cuenta como texto legal íntegro
            texto = (REPO_ROOT / doc_rel).read_text(encoding="utf-8", errors="replace")
            if len(texto) >= 500 and any(m in texto for m in marcas_texto_integro):
                tiene_texto_integro = True
                break
        assert tiene_texto_integro, (
            f"Componente frontend FULL_TEXT_VERIFIED sin texto legal íntegro (solo banner): {comp['component_id']}"
        )


def test_reconciliador_falla_si_paquete_efectivo_se_reclasifica_como_excluido() -> None:
    """L01-11 (#3): reclasificar un componente efectivamente redistribuido como excluido debe fallar."""
    manifiesto = _cargar_manifiesto()
    manifiesto_mutado = json.loads(json.dumps(manifiesto))
    manifiesto_mutado["verified_not_redistributed_pypi"].append("aiohttp")
    manifiesto_mutado["components"] = [c for c in manifiesto_mutado["components"] if c["name"] != "aiohttp"]

    errores = validar_manifiesto_contra_inventario_efectivo(manifiesto_mutado, {"aiohttp", "nicegui"})
    assert len(errores) == 2


# ── 2. Preservación de Hermes, OFL-1.1 por familia y sky_claw.spec ───────────


def test_third_party_notices_preserva_hermes_ofl_y_obligaciones_pendientes() -> None:
    """THIRD_PARTY_NOTICES.md conserva Hermes Agent, 4 familias OFL, nativos, NiceGUI y reservas PR-LIC-02/04."""
    texto = NOTICES_PATH.read_text(encoding="utf-8")
    for requerido in (
        "Hermes Agent",
        "Nous Research",
        "Cinzel",
        "Cinzel Decorative",
        "EB Garamond",
        "Noto Sans Runic",
        "Spline Sans Mono",
        "PyInstaller",
        "Bootloader Exception",
        "OpenSSL",
        "DOMPurify",
        "PR-LIC-02",
        "PR-LIC-04",
    ):
        assert requerido in texto, f"Falta referencia obligatoria en THIRD_PARTY_NOTICES.md: {requerido}"


def test_fuentes_ofl_txt_presente_con_cuatro_familias() -> None:
    """sky_claw/app/gui/assets/fonts/OFL.txt existe con texto OFL-1.1 íntegro y las 4 familias."""
    assert FONTS_OFL_PATH.is_file(), "Falta sky_claw/app/gui/assets/fonts/OFL.txt"
    contenido = FONTS_OFL_PATH.read_text(encoding="utf-8")
    assert "SIL OPEN FONT LICENSE Version 1.1" in contenido
    for copyright_esperado in (
        "Copyright 2020 The Cinzel Project Authors",
        "Copyright 2017 The EB Garamond Project Authors",
        "Copyright 2022 The Noto Project Authors",
        "Copyright 2022 The Spline Sans Mono Project Authors",
    ):
        assert copyright_esperado in contenido


def test_sky_claw_spec_empaqueta_avisos_y_licencias() -> None:
    """Las datas del spec con destino sky_claw/legal son exactamente LICENSE, NOTICES y licenses/third_party."""
    legales = {
        (origen, destino)
        for origen, destino in leer_datas_del_spec(SPEC_PATH)
        if destino == "sky_claw/legal" or destino.startswith("sky_claw/legal/")
    }
    assert legales == _DATAS_LEGALES_ESPERADAS_SPEC


def test_todo_documento_del_manifiesto_viaja_en_el_bundle_congelado(tmp_path: Path) -> None:
    """Con las datas reales del spec copiadas como en sys._MEIPASS, el export sale íntegro y con el LICENSE GPLv3."""
    from sky_claw.__main__ import exportar_licencias_terceros

    bundle = tmp_path / "meipass"
    materializar_datas_en_bundle(REPO_ROOT, leer_datas_del_spec(SPEC_PATH), bundle)
    destino = tmp_path / "licencias_exportadas"

    codigo = exportar_licencias_terceros(destino, origen_base=bundle)

    assert codigo == 0
    for doc in _cargar_manifiesto()["documents"]:
        exportado = destino / doc["path"]
        assert exportado.is_file(), f"Documento del manifiesto ausente del bundle congelado: {doc['path']}"
        assert _sha256_archivo(exportado) == doc["sha256"]
    licencia_repo = (REPO_ROOT / "LICENSE").read_bytes().replace(b"\r\n", b"\n")
    assert (destino / "LICENSE").read_bytes() == licencia_repo


def test_export_prefiere_sky_claw_legal_frente_a_documentos_ajenos_en_la_raiz(tmp_path: Path) -> None:
    """En site-packages o _MEIPASS, un LICENSE/manifest/aviso ajeno en la raíz no desplaza a ``sky_claw/legal``.

    Se enumeran todos los documentos que viajan bajo ``sky_claw/legal``: cada uno tiene un gemelo ajeno en
    la raíz (el manifest ajeno ni siquiera es JSON). El OFL vive fuera de ``sky_claw/legal`` en el bundle
    real, así que se resuelve por su ruta directa.
    """
    from sky_claw.__main__ import exportar_licencias_terceros

    bundle = tmp_path / "site_packages"
    legal = _crear_origen_minimo(bundle / "sky_claw" / "legal")
    ofl_rel = Path("sky_claw/app/gui/assets/fonts/OFL.txt")
    (bundle / ofl_rel).parent.mkdir(parents=True)
    (legal / ofl_rel).rename(bundle / ofl_rel)
    gemelos_ajenos = []
    for archivo in sorted(p for p in legal.rglob("*") if p.is_file()):
        ajeno = bundle / archivo.relative_to(legal)
        ajeno.parent.mkdir(parents=True, exist_ok=True)
        ajeno.write_bytes(b"contenido ajeno de otro paquete instalado\n")
        gemelos_ajenos.append(archivo.relative_to(legal).as_posix())
    assert set(gemelos_ajenos) == {
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "licenses/third_party/manifest.json",
        "licenses/third_party/texts/demo.txt",
    }
    destino = tmp_path / "salida"

    codigo = exportar_licencias_terceros(destino, origen_base=bundle)

    assert codigo == 0
    for rel in gemelos_ajenos:
        if rel != "licenses/third_party/manifest.json":
            assert (destino / rel).read_bytes() == (legal / rel).read_bytes(), rel


# ── 3. Exportación CLI --export-licenses y negativos L01-10 / L01-11 ─────────


def _crear_origen_minimo(base: Path, docs_extra: list[dict[str, Any]] | None = None) -> Path:
    """Crea un origen sintético completo y válido para probar mutaciones de exportación."""
    (base / "licenses" / "third_party" / "texts").mkdir(parents=True, exist_ok=True)
    (base / "sky_claw" / "app" / "gui" / "assets" / "fonts").mkdir(parents=True, exist_ok=True)
    pares = [
        ("LICENSE", b"GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n"),
        ("THIRD_PARTY_NOTICES.md", b"# Notices\n"),
        ("sky_claw/app/gui/assets/fonts/OFL.txt", b"SIL OPEN FONT LICENSE Version 1.1\n"),
        ("licenses/third_party/texts/demo.txt", b"MIT License\n"),
    ]
    docs: list[dict[str, Any]] = []
    for rel, raw in pares:
        p = base / rel
        p.write_bytes(raw)
        docs.append({"path": rel, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
    if docs_extra:
        docs.extend(docs_extra)
    componentes = [
        {
            "component_id": "pypi:demo@1.0.0",
            "name": "demo",
            "version": "1.0.0",
            "type": "pypi_package",
            "document_coverage": "FULL_TEXT_VERIFIED",
            "license_documents": ["licenses/third_party/texts/demo.txt"],
        }
    ]
    (base / "licenses" / "third_party" / "manifest.json").write_text(
        json.dumps({"schema_version": 1, "documents": docs, "components": componentes}), encoding="utf-8"
    )
    return base


def test_export_licenses_origen_minimo_sin_mutar_exporta_integro(tmp_path: Path) -> None:
    """Control positivo: cada negativo de abajo difiere de este origen válido en una sola mutación."""
    from sky_claw.__main__ import exportar_licencias_terceros

    origen = _crear_origen_minimo(tmp_path / "origen")
    destino = tmp_path / "salida"

    codigo = exportar_licencias_terceros(destino, origen_base=origen)

    assert codigo == 0
    for obligatorio in sorted(_DOCUMENTOS_LEGALES_OBLIGATORIOS_ESPERADOS):
        assert (destino / obligatorio).read_bytes() == (origen / obligatorio).read_bytes(), obligatorio


def test_export_licenses_falla_si_falta_documento_referenciado_por_componente_lgpl(tmp_path: Path) -> None:
    """L01-12 (M8): eliminar un texto legal referenciado por un componente LGPL falla sin crear destino."""
    from sky_claw.__main__ import exportar_licencias_terceros

    origen = _crear_origen_minimo(tmp_path / "origen_lgpl")
    mp = origen / "licenses" / "third_party" / "manifest.json"
    m = json.loads(mp.read_text(encoding="utf-8"))
    m["components"].append(
        {
            "component_id": "pypi:py7zr@1.1.3",
            "name": "py7zr",
            "version": "1.1.3",
            "type": "pypi_package",
            "document_coverage": "FULL_TEXT_VERIFIED",
            "license_documents": ["licenses/third_party/texts/lgpl_faltante.txt"],
        }
    )
    mp.write_text(json.dumps(m), encoding="utf-8")
    destino = tmp_path / "salida_lgpl_faltante"

    codigo = exportar_licencias_terceros(destino, origen_base=origen)

    assert codigo != 0
    assert not destino.exists()


def test_export_licenses_falla_si_hay_component_id_duplicado(tmp_path: Path) -> None:
    """L01-12: component_id duplicado en manifest.json falla cerrado sin crear destino."""
    from sky_claw.__main__ import exportar_licencias_terceros

    origen = _crear_origen_minimo(tmp_path / "origen_dup")
    mp = origen / "licenses" / "third_party" / "manifest.json"
    m = json.loads(mp.read_text(encoding="utf-8"))
    m["components"].append(dict(m["components"][0]))
    mp.write_text(json.dumps(m), encoding="utf-8")
    destino = tmp_path / "salida_dup"

    codigo = exportar_licencias_terceros(destino, origen_base=origen)

    assert codigo != 0
    assert not destino.exists()


def test_export_licenses_exporta_paquete_integro_incluso_sin_stdout_ni_stderr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """--export-licenses exporta todos los documentos y verifica sus hashes con stdout/stderr=None."""
    from sky_claw.__main__ import exportar_licencias_terceros

    with tempfile.TemporaryDirectory(prefix="skyclaw_lic_export_") as base_externa:
        destino = Path(base_externa) / "licencias_exportadas"
        monkeypatch.setattr(sys, "stdout", None)
        monkeypatch.setattr(sys, "stderr", None)

        codigo = exportar_licencias_terceros(destino, origen_base=REPO_ROOT)

        assert codigo == 0
        for obligatorio in sorted(_DOCUMENTOS_LEGALES_OBLIGATORIOS_ESPERADOS):
            assert (destino / obligatorio).is_file(), f"Falta documento obligatorio exportado: {obligatorio}"
        assert (destino / "licenses" / "third_party" / "manifest.json").is_file()
        manifiesto = _cargar_manifiesto()
        for doc in manifiesto["documents"]:
            exportado = destino / doc["path"]
            assert exportado.is_file(), f"Falta documento exportado: {doc['path']}"
            assert _sha256_archivo(exportado) == doc["sha256"]


def test_export_licenses_falla_cerrado_si_destino_ya_existe(tmp_path: Path) -> None:
    """No sobrescribe ni borra un directorio existente."""
    from sky_claw.__main__ import exportar_licencias_terceros

    destino = tmp_path / "existente"
    destino.mkdir()
    marcador = destino / "archivo_usuario.txt"
    marcador.write_text("no tocar", encoding="utf-8")

    codigo = exportar_licencias_terceros(destino, origen_base=REPO_ROOT)

    assert codigo != 0
    assert marcador.read_text(encoding="utf-8") == "no tocar"


@pytest.mark.parametrize(
    "ruta_peligrosa",
    [
        "/etc/passwd",
        "C:\\Windows\\System32\\evil.txt",
        "C:evil.txt",
        "\\\\server\\share\\evil.txt",
        "\\\\?\\C:\\evil.txt",
        "licenses\\third_party\\texts\\..\\evil.txt",
        "licenses/third_party/texts/../evil.txt",
        "licenses/third_party/texts/demo.txt:ads",
        "licenses/third_party/texts/CON.txt",
        "licenses/third_party/texts/nul",
        "licenses/third_party/texts/sub/anidado.txt",
        "sky_claw/config.py",
    ],
)
def test_export_licenses_rechaza_rutas_peligrosas_windows_y_fuera_de_perimetro(
    tmp_path: Path, ruta_peligrosa: str
) -> None:
    """L01-10 / L01-11 (#5): rechaza rutas absolutas, backslashes, traversal, ADS, reservadas y fuera de perímetro."""
    from sky_claw.__main__ import exportar_licencias_terceros

    origen = _crear_origen_minimo(
        tmp_path / "origen",
        docs_extra=[{"path": ruta_peligrosa, "bytes": 4, "sha256": hashlib.sha256(b"abcd").hexdigest()}],
    )
    destino = tmp_path / "salida_rechazada"

    codigo = exportar_licencias_terceros(destino, origen_base=origen)

    assert codigo != 0
    assert not destino.exists()


def test_export_licenses_rechaza_colision_case_insensitive_windows(tmp_path: Path) -> None:
    """L01-10 / L01-11 (#6): dos rutas que colisionan bajo semántica Windows (Demo.txt vs demo.txt) fallan cerrado."""
    from sky_claw.__main__ import exportar_licencias_terceros

    origen = _crear_origen_minimo(tmp_path / "origen")
    raw = b"MIT License\n"
    # Añadir entrada con diferente casing en manifest.json
    mp = origen / "licenses" / "third_party" / "manifest.json"
    m = json.loads(mp.read_text(encoding="utf-8"))
    m["documents"].append(
        {
            "path": "licenses/third_party/texts/DEMO.txt",
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
    )
    mp.write_text(json.dumps(m), encoding="utf-8")
    destino = tmp_path / "salida_colision"

    codigo = exportar_licencias_terceros(destino, origen_base=origen)

    assert codigo != 0
    assert not destino.exists()


@pytest.mark.parametrize("obligatorio", sorted(_DOCUMENTOS_LEGALES_OBLIGATORIOS_ESPERADOS))
def test_export_licenses_falla_si_falta_documento_obligatorio_en_manifiesto(tmp_path: Path, obligatorio: str) -> None:
    """L01-10 / L01-11 (#4): quitar del manifiesto cualquier documento obligatorio (enumerados) falla cerrado."""
    from sky_claw.__main__ import exportar_licencias_terceros

    origen = _crear_origen_minimo(tmp_path / "origen")
    mp = origen / "licenses" / "third_party" / "manifest.json"
    m = json.loads(mp.read_text(encoding="utf-8"))
    m["documents"] = [d for d in m["documents"] if d["path"] != obligatorio]
    mp.write_text(json.dumps(m), encoding="utf-8")
    destino = tmp_path / "salida_incompleta"

    codigo = exportar_licencias_terceros(destino, origen_base=origen)

    assert codigo != 0
    assert not destino.exists()


def test_rollback_elimina_solo_archivos_creados_y_preserva_archivo_ajeno(tmp_path: Path) -> None:
    """L01-10 / L01-11 (#7): el rollback nunca borra un archivo ajeno presente en el árbol."""
    from sky_claw.__main__ import _rollback_creados

    raiz = tmp_path / "export_parcial"
    subdir = raiz / "licenses"
    subdir.mkdir(parents=True)
    creado = subdir / "creado.txt"
    creado.write_text("mio", encoding="utf-8")
    ajeno = subdir / "archivo_tercero.txt"
    ajeno.write_text("intocable", encoding="utf-8")

    _rollback_creados([creado], [raiz, subdir])

    assert not creado.exists()
    assert ajeno.is_file()
    assert ajeno.read_text(encoding="utf-8") == "intocable"


def test_export_licenses_falla_cerrado_si_archivo_fuente_esta_alterado_y_limpia(tmp_path: Path) -> None:
    """Un documento alterado respecto al manifiesto provoca fallo cerrado sin crear destino."""
    from sky_claw.__main__ import exportar_licencias_terceros

    origen = _crear_origen_minimo(tmp_path / "origen")
    (origen / "licenses" / "third_party" / "texts" / "demo.txt").write_bytes(b"alterado")
    destino = tmp_path / "salida_fallida"

    codigo = exportar_licencias_terceros(destino, origen_base=origen)

    assert codigo != 0
    assert not destino.exists()


def test_export_licenses_falla_cerrado_si_manifiesto_es_invalido(tmp_path: Path) -> None:
    """Manifiesto JSON corrupto falla cerrado sin dejar directorio destino."""
    from sky_claw.__main__ import exportar_licencias_terceros

    origen_falso = tmp_path / "origen_roto"
    (origen_falso / "licenses" / "third_party").mkdir(parents=True)
    (origen_falso / "licenses" / "third_party" / "manifest.json").write_text("{corrupto", encoding="utf-8")
    destino = tmp_path / "salida_rota"

    codigo = exportar_licencias_terceros(destino, origen_base=origen_falso)

    assert codigo != 0
    assert not destino.exists()


def test_export_licenses_rechaza_destino_dentro_del_origen() -> None:
    """Rechaza exportar dentro del propio directorio origen (ej. sys._MEIPASS)."""
    from sky_claw.__main__ import exportar_licencias_terceros

    destino_interno = REPO_ROOT / "licenses" / "third_party" / "subdir_prohibido"
    codigo = exportar_licencias_terceros(destino_interno, origen_base=REPO_ROOT)

    assert codigo != 0
    assert not destino_interno.exists()


def test_export_licenses_rechaza_symlink_en_destino(tmp_path: Path) -> None:
    """Rechaza un enlace simbólico como destino o padre."""
    from sky_claw.__main__ import exportar_licencias_terceros

    objetivo = tmp_path / "objetivo"
    objetivo.mkdir()
    enlace = tmp_path / "enlace"
    try:
        os.symlink(objetivo, enlace, target_is_directory=True)
    except OSError:
        pytest.skip("El entorno Windows actual no permite crear symlinks sin privilegios")

    codigo = exportar_licencias_terceros(enlace / "salida", origen_base=REPO_ROOT)
    assert codigo != 0
    assert not (objetivo / "salida").exists()


# ── 4. Invariantes y negativos AAA de PKG-02 (frontend nicegui==4.2.0, P1-D) ──


def validar_integridad_manifiesto_pkg02(
    manifiesto: dict[str, Any],
    raiz_repo: Path,
    paquetes_lock: dict[str, str] | None = None,
) -> list[str]:
    """Valida esquema, duplicados, ausencia de documentos, hashes, versiones y cobertura honesta."""
    errores: list[str] = []
    if manifiesto.get("schema_version") != 1:
        errores.append(f"schema_version inválido: {manifiesto.get('schema_version')!r}")

    docs_por_ruta: dict[str, dict[str, Any]] = {}
    for doc in manifiesto.get("documents", []):
        rel = doc.get("path", "")
        docs_por_ruta[rel] = doc
        ruta = raiz_repo / rel
        if not ruta.is_file():
            errores.append(f"Documento ausente en disco: {rel}")
            continue
        datos = ruta.read_bytes().replace(b"\r\n", b"\n")
        if len(datos) != doc.get("bytes"):
            errores.append(f"Tamaño incompatible para {rel}: real={len(datos)} manifiesto={doc.get('bytes')}")
        sha_real = hashlib.sha256(datos).hexdigest()
        if sha_real != doc.get("sha256"):
            errores.append(f"Hash SHA-256 incorrecto para {rel}: real={sha_real} manifiesto={doc.get('sha256')}")
        if not doc.get("referenced_by"):
            errores.append(f"Referencia incompleta (referenced_by vacío) en documento: {rel}")

    ids_vistos: set[str] = set()
    for comp in manifiesto.get("components", []):
        cid = comp.get("component_id", "<sin-id>")
        if cid in ids_vistos:
            errores.append(f"component_id duplicado en manifiesto: {cid}")
        ids_vistos.add(cid)
        tipo = comp.get("type")
        version = str(comp.get("version", "")).strip()
        cobertura = comp.get("document_coverage")
        docs_ref = comp.get("license_documents") or []
        if not docs_ref:
            errores.append(f"Referencia incompleta (sin license_documents) en componente: {cid}")
        for ref in docs_ref:
            if ref not in docs_por_ruta:
                errores.append(f"Referencia incompleta: {cid} apunta a documento ausente del índice: {ref}")

        if paquetes_lock is not None and tipo == "pypi_package":
            nombre = comp.get("name", "")
            ver_lock = paquetes_lock.get(nombre)
            if ver_lock is None or version != ver_lock:
                errores.append(f"Versión incompatible para {cid}: manifiesto={version!r} lock={ver_lock!r}")

        if tipo == "vendored_frontend_asset" and cobertura == "FULL_TEXT_VERIFIED":
            if version.lower() in ("", "unverified", "bundled"):
                errores.append(f"Versión incompatible para componente FULL_TEXT_VERIFIED {cid}: {version!r}")
            if comp.get("license_concluded") == "NOASSERTION":
                errores.append(f"FULL_TEXT_VERIFIED incompatible con NOASSERTION en {cid}")
            if comp.get("compliance_status") == "LEGAL_REVIEW_REQUIRED":
                errores.append(f"FULL_TEXT_VERIFIED incompatible con LEGAL_REVIEW_REQUIRED en {cid}")
            ev = str(comp.get("evidence_status", ""))
            if ev not in ("VERIFIED_PRIMARY_SOURCE", "VERIFIED_EXACT_ARTIFACT", "SUPPORTED_BY_METADATA"):
                errores.append(f"FULL_TEXT_VERIFIED incompatible con evidence_status={ev!r} en {cid}")
            if len(docs_ref) < 2:
                errores.append(f"FULL_TEXT_VERIFIED {cid} requiere al menos 2 documentos (texto íntegro + índice)")
            for campo_req in ("license_declared", "evidence_status", "remediation_phase", "source_obligation"):
                if not comp.get(campo_req):
                    errores.append(f"Campo obligatorio {campo_req} ausente en componente FULL_TEXT_VERIFIED {cid}")

    return errores


def test_pkg02_frontend_versiones_exactas_echarts_individual_y_cobertura_honesta() -> None:
    """PKG-02/02B/P1-D: versiones exactas en nicegui==4.2.0, CodeMirror/Mermaid resueltos y Plotly honesto."""
    manifiesto = _cargar_manifiesto()
    lock_np = _parsear_paquetes_lock(REPO_ROOT / "requirements-native-parallax.lock")
    lock_base = _parsear_paquetes_lock(REPO_ROOT / "requirements.lock")

    # lxml-html-clean==0.4.7 reconciliado en locks y mantenido como no redistribuido
    assert lock_base["lxml-html-clean"] == "0.4.7"
    assert lock_np["lxml-html-clean"] == "0.4.7"
    assert "lxml-html-clean" in manifiesto["verified_not_redistributed_pypi"]

    # Cero errores de integridad general en el manifiesto real
    assert validar_integridad_manifiesto_pkg02(manifiesto, REPO_ROOT, paquetes_lock=lock_np) == []

    vendorizados = {c["component_id"]: c for c in manifiesto["components"] if c["type"] == "vendored_frontend_asset"}

    # P1-D: sass e immutable ya no se vendorizan en nicegui 4.x; no pueden reaparecer sin auditoría
    assert "js:immutable" not in vendorizados
    assert "js:sass" not in vendorizados

    # Ningún componente frontend queda en 'unverified' o 'bundled'
    for vid, vcomp in vendorizados.items():
        assert str(vcomp["version"]).strip().lower() not in ("", "unverified", "bundled"), (
            f"{vid} conserva versión sin verificar: {vcomp['version']!r}"
        )

    # Componentes resueltos con cobertura documental completa en nicegui 4.2.0 (P1-D)
    esperados_verificados: dict[str, tuple[str, str]] = {
        "js:quasar": ("2.35.3", "MIT"),
        "js:vue": ("3.5.44", "MIT"),
        "js:socket.io-client": ("4.8.4", "MIT"),
        "js:tailwindcss": ("4.3.4", "MIT"),
        "js:unocss": ("66.12.0", "MIT"),
        "js:threejs": ("r187 (three 0.187.0) / tween.js 25.0.0", "MIT"),
        "js:xterm": ("6.0.0 / addon-fit 0.11.0 / addon-web-links 0.12.0", "MIT"),
        "js:echarts": ("echarts 6.1.0 / echarts-gl 2.1.0", "Apache-2.0 AND BSD-3-Clause AND BSD-2-Clause AND 0BSD"),
        "js:ag-grid-community": ("36.2.0", "MIT"),
        "js:uplot": ("1.6.32", "MIT"),
        "js:codemirror": ("6.0.2", "MIT"),
        "js:mermaid": (
            "11.17.2",
            "MIT AND ISC AND BSD-3-Clause AND Apache-2.0 AND Unlicense",
        ),
    }
    for vid, (ver_esperada, lic_esperada) in esperados_verificados.items():
        comp = vendorizados[vid]
        assert comp["version"] == ver_esperada, f"Versión inesperada en {vid}: {comp['version']!r}"
        assert comp["license_concluded"] == lic_esperada, f"SPDX inesperado en {vid}: {comp['license_concluded']!r}"
        assert comp["document_coverage"] == "FULL_TEXT_VERIFIED", f"{vid} debería ser FULL_TEXT_VERIFIED"
        assert comp["compliance_status"] == "REQUIRES_NOTICE_PACKAGING"

    # ECharts preserva licencias individuales de ECharts, ECharts GL, NOTICE de Apache y transitivos reales.
    # Los textos byte-idénticos a los auditados en 6.0.0/2.0.9 conservan su nombre (deduplicación por SHA-256 LF);
    # el NOTICE de 6.1.0 cambió (año de copyright) y se versiona aparte.
    docs_echarts = " ".join(vendorizados["js:echarts"]["license_documents"])
    for marca in (
        "echarts_6.0.0_LICENSE",
        "echarts_6.1.0_NOTICE",
        "echarts_6.0.0_LICENSE_d3",
        "echarts_gl_2.0.9_LICENSE",
        "zrender",
        "claygl",
        "tslib",
    ):
        assert marca in docs_echarts, f"Falta documento individual de ECharts ({marca}) en {docs_echarts}"

    # Xterm preserva los 3 textos verbatim (xterm + addon-fit + addon-web-links; byte-idénticos en 6.0.0/0.11.0/0.12.0)
    docs_xterm = " ".join(vendorizados["js:xterm"]["license_documents"])
    for marca in ("xterm_5.5.0_LICENSE", "addon_fit_0.10.0_LICENSE", "addon_web_links_0.11.0_LICENSE"):
        assert marca in docs_xterm, f"Falta documento verbatim de Xterm ({marca}) en {docs_xterm}"

    # CodeMirror 6.0.2 (PKG-02B, P1-D) preserva los textos non-@uiw deduplicados + LICENSE raíz @uiw (auditado en v4.25.2)
    docs_cm = " ".join(vendorizados["js:codemirror"]["license_documents"])
    for marca in ("codemirror_6.0.2_LICENSE", "uiw_react_codemirror_4.25.2_LICENSE", "babel_runtime_7.28.4_LICENSE"):
        assert marca in docs_cm, f"Falta documento verbatim de CodeMirror ({marca}) en {docs_cm}"
    assert len(vendorizados["js:codemirror"]["license_documents"]) >= 14

    # Mermaid 11.17.2 (P1-D) y dompurify@3.5.1: elección Apache-2.0 registrada por el propietario (PR-LIC-05)
    assert vendorizados["js:mermaid"]["source_obligation"] == "NONE"
    assert len(vendorizados["js:mermaid"]["license_documents"]) >= 50
    docs_mermaid = " ".join(vendorizados["js:mermaid"]["license_documents"])
    for marca in ("mermaid_dep_fastdom_README_License_section", "mermaid_dep_strictdom_README_License_section"):
        assert marca in docs_mermaid, f"Falta el texto MIT verbatim tomado del README de {marca} en {docs_mermaid}"
    assert vendorizados["js:dompurify"]["license_concluded"] == "Apache-2.0"
    assert vendorizados["js:dompurify"]["source_obligation"] == "NONE"

    # Plotly.js (PKG-02C; nicegui 4.2.0 trae 4.2.0): excluido de SkyClawApp.exe en ambos perfiles (base y native-parallax);
    # no debe figurar en verified_not_redistributed_pypi (lista exclusiva de PyPI) y conserva textos históricos.
    plotly = vendorizados["js:plotly"]
    assert "js:plotly" not in manifiesto["verified_not_redistributed_pypi"]
    assert "plotly" not in manifiesto["verified_not_redistributed_pypi"]
    assert plotly["version"] == "4.2.0"
    assert plotly["license_concluded"] == "NOASSERTION"
    assert plotly["document_coverage"] == "PENDING_DOCUMENTARY_EVIDENCE"
    assert plotly["compliance_status"] == "NOT_REDISTRIBUTED_IN_EXECUTABLES"
    assert plotly["redistributed_in_executables"] is False
    assert plotly["excluded_from_executables"] == ["base", "native-parallax"]
    assert "jsonlint-lines-primitives" in plotly["unresolved_questions"]
    assert "xtend" in plotly["unresolved_questions"]
    docs_plotly = " ".join(plotly["license_documents"])
    for marca in ("plotly_js_3.1.1_LICENSE", "plotly_mapbox_gl_1.13.4_LICENSE", "maplibre_gl_4.7.1_LICENSE"):
        assert marca in docs_plotly, f"Falta documento verbatim resuelto de Plotly ({marca}) en {docs_plotly}"

    # Conciliación de threads #4810620644 (CodeMirror: en 4.2.0 son 32 @codemirror/* -> suma 55) y #4810620649
    avisos = NOTICES_PATH.read_text(encoding="utf-8")
    assert "32 `@codemirror/*`" in avisos
    assert "pad-left" in avisos and "repeat-string" in avisos


def test_validar_integridad_manifiesto_pkg02_acepta_manifiesto_sintetico_valido(tmp_path: Path) -> None:
    """Thread #4806394292 / #4806405545: test unitario positivo aislado sobre manifiesto sintético válido."""
    # Arrange
    origen = _crear_origen_minimo(tmp_path / "origen_valido")
    manifiesto = json.loads((origen / "licenses" / "third_party" / "manifest.json").read_text(encoding="utf-8"))
    for doc in manifiesto["documents"]:
        doc["referenced_by"] = ["pypi:demo@1.0.0"]
    manifiesto["components"].extend(
        [
            {
                "component_id": "js:demo-verificado",
                "name": "demo-verificado",
                "version": "1.2.3",
                "type": "vendored_frontend_asset",
                "license_declared": "MIT",
                "license_concluded": "MIT",
                "source_obligation": "NO",
                "evidence_status": "VERIFIED_PRIMARY_SOURCE",
                "compliance_status": "REQUIRES_NOTICE_PACKAGING",
                "remediation_phase": "PR-LIC-04-PKG02B",
                "document_coverage": "FULL_TEXT_VERIFIED",
                "license_documents": [
                    "licenses/third_party/texts/demo.txt",
                    "THIRD_PARTY_NOTICES.md",
                ],
            },
            {
                "component_id": "js:demo-pendiente",
                "name": "demo-pendiente",
                "version": "2.0.0",
                "type": "vendored_frontend_asset",
                "license_declared": "MIT",
                "license_concluded": "NOASSERTION",
                "source_obligation": "NO",
                "evidence_status": "PARTIAL_PRIMARY_SOURCE",
                "compliance_status": "LEGAL_REVIEW_REQUIRED",
                "remediation_phase": "PR-LIC-04-PKG02B",
                "document_coverage": "PENDING_DOCUMENTARY_EVIDENCE",
                "license_documents": ["licenses/third_party/texts/demo.txt"],
            },
        ]
    )

    # Act
    errores = validar_integridad_manifiesto_pkg02(manifiesto, origen, paquetes_lock={"demo": "1.0.0"})

    # Assert
    assert errores == []


def test_pkg02b_correspondencia_contra_paquete_nicegui_instalado() -> None:
    """Thread #4806405568 / #4806405545: oráculo independiente contra el paquete nicegui instalado real."""
    import importlib.metadata

    import nicegui

    lock_base = _parsear_paquetes_lock(REPO_ROOT / "requirements.lock")
    ver_instalada = importlib.metadata.version("nicegui")
    if ver_instalada != lock_base["nicegui"]:
        if os.environ.get("SKYCLAW_CERTIFY_NICEGUI_MATCH") == "1":
            pytest.fail(
                f"Modo certificante activo: nicegui instalado ({ver_instalada}) difiere del lock ({lock_base['nicegui']})"
            )
        pytest.skip(
            f"Entorno local no certificante: nicegui instalado ({ver_instalada}) difiere del lock ({lock_base['nicegui']})"
        )

    raiz_ng = Path(nicegui.__file__).resolve().parent
    manifiesto = _cargar_manifiesto()
    vendorizados = {c["component_id"]: c for c in manifiesto["components"] if c["type"] == "vendored_frontend_asset"}

    # 1. nicegui 4.x ya no trae immutable ni sass: si reaparecen, hay que auditarlos antes de redistribuirlos
    assert not (raiz_ng / "static" / "immutable.es.js").exists()
    assert not (raiz_ng / "static" / "sass.default.js").exists()

    # 2. tailwindcss.min.js real contiene la versión exacta declarada
    tw_txt = (raiz_ng / "static" / "tailwindcss.min.js").read_text(encoding="utf-8", errors="replace")
    assert f'"{vendorizados["js:tailwindcss"]["version"]}"' in tw_txt

    # 2b. P1-D: los banners reales de los estáticos coinciden con la versión declarada de cada entrada
    banners = (
        ("js:quasar", "quasar.umd.prod.js", r"Quasar Framework v([0-9.]+)"),
        ("js:vue", "vue.esm-browser.prod.js", r"vue v([0-9.]+)"),
        ("js:socket.io-client", "socket.io.min.js", r"Socket\.IO v([0-9.]+)"),
        ("js:dompurify", "dompurify.mjs", r"DOMPurify ([0-9.]+)"),
    )
    for cid, estatico, patron in banners:
        cabecera = (raiz_ng / "static" / estatico).read_text(encoding="utf-8", errors="replace")[:600]
        m_ver = re.search(patron, cabecera)
        assert m_ver is not None, f"Sin banner de versión en {estatico}"
        assert vendorizados[cid]["version"] == m_ver.group(1), f"{cid}: manifiesto != banner de {estatico}"

    # 3. package-lock.json embebidos en nicegui/elements/* coinciden con las versiones del manifiesto
    comprobaciones = [
        ("codemirror", "codemirror", "js:codemirror"),
        ("mermaid", "mermaid", "js:mermaid"),
        ("plotly", "plotly.js", "js:plotly"),
        ("aggrid", "ag-grid-community", "js:ag-grid-community"),
        ("uplot", "uplot", "js:uplot"),
    ]
    for subdir, npm_pkg, cid in comprobaciones:
        lock_json = json.loads((raiz_ng / "elements" / subdir / "package-lock.json").read_text(encoding="utf-8"))
        ver_npm = lock_json["packages"][f"node_modules/{npm_pkg}"]["version"]
        assert vendorizados[cid]["version"] == ver_npm, (
            f"Desajuste entre nicegui instalado ({npm_pkg}@{ver_npm}) y manifest.json ({cid}={vendorizados[cid]['version']})"
        )

    # 4. ECharts + ECharts GL y Xterm + addons coinciden con los lockfiles reales de nicegui
    ech_lock = json.loads((raiz_ng / "elements" / "echart" / "package-lock.json").read_text(encoding="utf-8"))
    assert ech_lock["packages"]["node_modules/echarts"]["version"] in vendorizados["js:echarts"]["version"]
    assert ech_lock["packages"]["node_modules/echarts-gl"]["version"] in vendorizados["js:echarts"]["version"]

    xt_lock = json.loads((raiz_ng / "elements" / "xterm" / "package-lock.json").read_text(encoding="utf-8"))
    for pkg_xt in ("@xterm/xterm", "@xterm/addon-fit", "@xterm/addon-web-links"):
        assert xt_lock["packages"][f"node_modules/{pkg_xt}"]["version"] in vendorizados["js:xterm"]["version"]


def test_negativo_ausencia_de_documento_frontend_falla(tmp_path: Path) -> None:
    """AAA negativo: la ausencia en disco de un LICENSE frontend se detecta y bloquea --export-licenses."""
    from sky_claw.__main__ import exportar_licencias_terceros

    # Arrange
    origen = _crear_origen_minimo(tmp_path / "origen_ausente")
    (origen / "licenses" / "third_party" / "texts" / "demo.txt").unlink()
    manifiesto = json.loads((origen / "licenses" / "third_party" / "manifest.json").read_text(encoding="utf-8"))

    # Act
    errores = validar_integridad_manifiesto_pkg02(manifiesto, origen)
    codigo_export = exportar_licencias_terceros(tmp_path / "export_ausente", origen_base=origen)

    # Assert
    assert any("Documento ausente en disco" in e for e in errores)
    assert codigo_export != 0
    assert not (tmp_path / "export_ausente").exists()


def test_negativo_hash_incorrecto_en_documento_frontend_falla(tmp_path: Path) -> None:
    """AAA negativo: un hash SHA-256 incorrecto en manifest.json se detecta y bloquea --export-licenses."""
    from sky_claw.__main__ import exportar_licencias_terceros

    # Arrange
    origen = _crear_origen_minimo(tmp_path / "origen_hash")
    mp = origen / "licenses" / "third_party" / "manifest.json"
    manifiesto = json.loads(mp.read_text(encoding="utf-8"))
    manifiesto["documents"][-1]["sha256"] = "0" * 64
    mp.write_text(json.dumps(manifiesto), encoding="utf-8")

    # Act
    errores = validar_integridad_manifiesto_pkg02(manifiesto, origen)
    codigo_export = exportar_licencias_terceros(tmp_path / "export_hash", origen_base=origen)

    # Assert
    assert any("Hash SHA-256 incorrecto" in e for e in errores)
    assert codigo_export != 0
    assert not (tmp_path / "export_hash").exists()


def test_negativo_version_incompatible_y_bundled_en_full_text_falla(tmp_path: Path) -> None:
    """AAA negativo: versión incompatible contra lock o 'bundled' en FULL_TEXT_VERIFIED fallan."""
    # Arrange
    origen = _crear_origen_minimo(tmp_path / "origen_ver")
    manifiesto = json.loads((origen / "licenses" / "third_party" / "manifest.json").read_text(encoding="utf-8"))
    for doc in manifiesto["documents"]:
        doc["referenced_by"] = ["pypi:demo@1.0.0"]
    manifiesto["components"].append(
        {
            "component_id": "js:immutable",
            "name": "immutable",
            "version": "bundled",
            "type": "vendored_frontend_asset",
            "license_concluded": "MIT",
            "compliance_status": "REQUIRES_NOTICE_PACKAGING",
            "document_coverage": "FULL_TEXT_VERIFIED",
            "license_documents": ["licenses/third_party/texts/demo.txt"],
        }
    )

    # Act
    errores = validar_integridad_manifiesto_pkg02(manifiesto, origen, paquetes_lock={"demo": "2.0.0"})

    # Assert
    assert any("Versión incompatible para pypi:demo@1.0.0" in e for e in errores)
    assert any("Versión incompatible para componente FULL_TEXT_VERIFIED js:immutable" in e for e in errores)


def test_negativo_referencia_incompleta_en_componente_frontend_falla(tmp_path: Path) -> None:
    """AAA negativo: un componente que referencia un NOTICE ausente del índice falla cerrado."""
    from sky_claw.__main__ import exportar_licencias_terceros

    # Arrange
    origen = _crear_origen_minimo(tmp_path / "origen_ref")
    mp = origen / "licenses" / "third_party" / "manifest.json"
    manifiesto = json.loads(mp.read_text(encoding="utf-8"))
    for doc in manifiesto["documents"]:
        doc["referenced_by"] = ["pypi:demo@1.0.0"]
    manifiesto["components"].append(
        {
            "component_id": "js:echarts",
            "name": "apache-echarts",
            "version": "echarts 6.0.0 / echarts-gl 2.0.9",
            "type": "vendored_frontend_asset",
            "license_concluded": "Apache-2.0 AND BSD-3-Clause",
            "compliance_status": "REQUIRES_NOTICE_PACKAGING",
            "document_coverage": "FULL_TEXT_VERIFIED",
            "license_documents": ["licenses/third_party/texts/vendored_echarts_6.0.0_NOTICE_inexistente.txt"],
        }
    )
    mp.write_text(json.dumps(manifiesto), encoding="utf-8")

    # Act
    errores = validar_integridad_manifiesto_pkg02(manifiesto, origen)
    codigo_export = exportar_licencias_terceros(tmp_path / "export_ref", origen_base=origen)

    # Assert
    assert any("Referencia incompleta: js:echarts apunta a documento ausente" in e for e in errores)
    assert codigo_export != 0
    assert not (tmp_path / "export_ref").exists()


def test_negativo_full_text_verified_con_obligacion_sin_resolver_falla(tmp_path: Path) -> None:
    """AAA negativo: declarar FULL_TEXT_VERIFIED sobre un componente NOASSERTION o LEGAL_REVIEW_REQUIRED falla."""
    # Arrange
    origen = _crear_origen_minimo(tmp_path / "origen_falso_verde")
    manifiesto = json.loads((origen / "licenses" / "third_party" / "manifest.json").read_text(encoding="utf-8"))
    for doc in manifiesto["documents"]:
        doc["referenced_by"] = ["pypi:demo@1.0.0"]
    manifiesto["components"].append(
        {
            "component_id": "js:mermaid",
            "name": "mermaid",
            "version": "11.15.0",
            "type": "vendored_frontend_asset",
            "license_concluded": "NOASSERTION",
            "compliance_status": "LEGAL_REVIEW_REQUIRED",
            "document_coverage": "FULL_TEXT_VERIFIED",
            "license_documents": ["licenses/third_party/texts/demo.txt"],
        }
    )

    # Act
    errores = validar_integridad_manifiesto_pkg02(manifiesto, origen)

    # Assert
    assert any("FULL_TEXT_VERIFIED incompatible con NOASSERTION en js:mermaid" in e for e in errores)
    assert any("FULL_TEXT_VERIFIED incompatible con LEGAL_REVIEW_REQUIRED en js:mermaid" in e for e in errores)


def test_negativo_full_text_verified_rechaza_evidencia_parcial_doc_unico_y_id_duplicado(tmp_path: Path) -> None:
    """Thread #4806405554 / #4806394263: AAA negativo contra falso FULL_TEXT_VERIFIED, doc único e ID duplicado."""
    # Arrange
    origen = _crear_origen_minimo(tmp_path / "origen_pkg02b_neg")
    manifiesto = json.loads((origen / "licenses" / "third_party" / "manifest.json").read_text(encoding="utf-8"))
    for doc in manifiesto["documents"]:
        doc["referenced_by"] = ["pypi:demo@1.0.0"]
    comp_parcial = {
        "component_id": "js:falso-completo",
        "name": "falso-completo",
        "version": "1.0.0",
        "type": "vendored_frontend_asset",
        "license_declared": "MIT",
        "license_concluded": "MIT",
        "source_obligation": "NO",
        "evidence_status": "PARTIAL_PRIMARY_SOURCE",
        "compliance_status": "REQUIRES_NOTICE_PACKAGING",
        "remediation_phase": "PR-LIC-04-PKG02B",
        "document_coverage": "FULL_TEXT_VERIFIED",
        "license_documents": ["licenses/third_party/texts/demo.txt"],
    }
    manifiesto["components"].extend([comp_parcial, dict(comp_parcial)])

    # Act
    errores = validar_integridad_manifiesto_pkg02(manifiesto, origen)

    # Assert
    assert any("evidence_status='PARTIAL_PRIMARY_SOURCE'" in e for e in errores)
    assert any("requiere al menos 2 documentos" in e for e in errores)
    assert any("component_id duplicado en manifiesto: js:falso-completo" in e for e in errores)


# ── 5. Regresiones PKG-02C: exclusión de Plotly en SkyClawApp.exe ────────────


def validar_exclusion_plotly_en_inventario(inventario: Any) -> list[str]:
    """Valida formato real de inventory.json (entries/name) y falla si reaparece módulo o recurso Plotly."""
    if not isinstance(inventario, dict):
        return ["Inventario ausente o malformado: se esperaba un objeto JSON"]
    entradas = inventario.get("entries")
    if not isinstance(entradas, list) or len(entradas) == 0:
        return ["Inventario malformado o vacío: 'entries' debe ser una lista no vacía"]

    errores: list[str] = []
    for idx, entry in enumerate(entradas):
        if not isinstance(entry, dict):
            errores.append(f"Entrada malformada en inventario[{idx}]: se esperaba dict")
            continue
        ruta_raw = entry.get("name") if entry.get("name") is not None else entry.get("internal_path")
        ruta = str(ruta_raw or "").strip().replace("\\", "/")
        if not ruta:
            errores.append(f"Entrada sin 'name' ni 'internal_path' en inventario[{idx}]")
            continue
        ruta_low = ruta.lower()
        contenedor = str(entry.get("container", ""))
        if ruta_low == "nicegui.elements.plotly" or ruta_low.startswith("nicegui.elements.plotly."):
            errores.append(f"Módulo Python Plotly prohibido en inventario ({contenedor}): {ruta}")
        elif ruta_low == "nicegui/elements/plotly" or ruta_low.startswith("nicegui/elements/plotly/"):
            errores.append(f"Recurso Plotly prohibido en inventario ({contenedor}): {ruta}")
    return errores


def _extraer_tramo_filtrado_plotly(codigo_spec: str) -> str:
    """Extrae el tramo real de sky_claw.spec que filtra a.datas y a.pure antes de PYZ y EXE."""
    marcador_analysis = "a = Analysis("
    marcador_inicio = "def _es_recurso_plotly_excluido("
    marcador_fin = "# PR-LIC-03B (B04/B13):"
    marcador_pyz = "pyz = PYZ("
    marcador_exe = "exe = EXE("

    pos_analysis = codigo_spec.find(marcador_analysis)
    pos_inicio = codigo_spec.find(marcador_inicio)
    pos_fin = codigo_spec.find(marcador_fin)
    pos_pyz = codigo_spec.find(marcador_pyz)
    pos_exe = codigo_spec.find(marcador_exe)

    assert pos_analysis != -1, f"No se encontró el límite '{marcador_analysis}' en sky_claw.spec"
    assert pos_inicio != -1, f"No se encontró el límite '{marcador_inicio}' en sky_claw.spec"
    assert pos_fin != -1, f"No se encontró el límite '{marcador_fin}' en sky_claw.spec"
    assert pos_pyz != -1, f"No se encontró el límite '{marcador_pyz}' en sky_claw.spec"
    assert pos_exe != -1, f"No se encontró el límite '{marcador_exe}' en sky_claw.spec"
    assert pos_analysis < pos_inicio < pos_fin < pos_pyz < pos_exe, (
        "Orden inesperado en sky_claw.spec: el tramo de filtrado Plotly debe ubicarse entre Analysis y PYZ/EXE"
    )
    return codigo_spec[pos_inicio:pos_fin]


def _ejecutar_spec_con_analysis_simulado(
    codigo_spec: str,
) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    """Ejecuta el tramo real de filtrado de sky_claw.spec sin requerir PyInstaller."""
    tramo_filtrado = _extraer_tramo_filtrado_plotly(codigo_spec)
    datas_iniciales: list[tuple[str, str, str]] = [
        ("nicegui/static/quasar.umd.prod.js", "quasar.umd.prod.js", "DATA"),
        ("nicegui/static/vue.esm-browser.prod.js", "vue.esm-browser.prod.js", "DATA"),
        ("nicegui/elements/echart/dist/index.js", "echart/index.js", "DATA"),
        (
            "sky_claw/legal/licenses/third_party/texts/vendored_plotly_js_3.1.1_LICENSE_8c45d9eaf50c.txt",
            "vendored_plotly_js.txt",
            "DATA",
        ),
        ("nicegui/elements/plotly/dist/index.js", "plotly/index.js", "DATA"),
        ("nicegui\\elements\\plotly\\plotly.js", "plotly/plotly.js", "DATA"),
    ]
    pure_iniciales: list[tuple[str, str, str]] = [
        ("nicegui.elements.echart", "echart.py", "PYMODULE"),
        ("nicegui.elements.codemirror", "codemirror.py", "PYMODULE"),
        ("nicegui.elements.plotly", "plotly/__init__.py", "PYMODULE"),
        ("nicegui.elements.plotly.plotly", "plotly/plotly.py", "PYMODULE"),
    ]

    class _FakeAnalysis:
        def __init__(self) -> None:
            self.datas = list(datas_iniciales)
            self.pure = list(pure_iniciales)

    fake_a = _FakeAnalysis()
    ns: dict[str, Any] = {"a": fake_a}
    exec(compile(tramo_filtrado, str(SPEC_PATH), "exec"), ns)  # noqa: S102
    return fake_a.datas, fake_a.pure


def _buscar_consumo_plotly_en_codigo(codigo: str, rel: str) -> list[str]:
    """Detecta imports estáticos, accesos `.plotly` e imports/getattr dinámicos de Plotly por AST."""
    import ast

    arbol = ast.parse(codigo, filename=rel)
    hallazgos: list[str] = []
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Import):
            for alias in nodo.names:
                if "plotly" in alias.name.lower():
                    hallazgos.append(f"{rel}: import {alias.name}")
        elif isinstance(nodo, ast.ImportFrom):
            mod = (nodo.module or "").lower()
            if "plotly" in mod or any("plotly" in a.name.lower() for a in nodo.names):
                hallazgos.append(f"{rel}: from {nodo.module} import ...")
        elif isinstance(nodo, ast.Attribute) and nodo.attr.lower() == "plotly":
            hallazgos.append(f"{rel}: .{nodo.attr}")
        elif isinstance(nodo, ast.Call):
            nombre_func = ""
            if isinstance(nodo.func, ast.Name):
                nombre_func = nodo.func.id
            elif isinstance(nodo.func, ast.Attribute):
                nombre_func = nodo.func.attr

            if nombre_func in {"__import__", "import_module"} and nodo.args:
                arg0 = nodo.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str) and "plotly" in arg0.value.lower():
                    hallazgos.append(f"{rel}: {nombre_func}({arg0.value!r})")
            elif nombre_func == "getattr" and len(nodo.args) >= 2:
                arg1 = nodo.args[1]
                if isinstance(arg1, ast.Constant) and isinstance(arg1.value, str) and "plotly" in arg1.value.lower():
                    hallazgos.append(f"{rel}: getattr(..., {arg1.value!r})")
    return hallazgos


def test_pkg02c_sky_claw_no_consume_plotly() -> None:
    """Revalida por AST que ningún módulo Python en sky_claw/ importe o use Plotly (estático o dinámico)."""
    # Auto-verificación del detector sobre imports y accesos dinámicos
    assert _buscar_consumo_plotly_en_codigo('__import__("nicegui.elements.plotly")', "<mem>")
    assert _buscar_consumo_plotly_en_codigo('importlib.import_module("nicegui.elements.plotly")', "<mem>")
    assert _buscar_consumo_plotly_en_codigo('getattr(ui, "plotly")', "<mem>")

    hallazgos: list[str] = []
    for ruta in (REPO_ROOT / "sky_claw").rglob("*.py"):
        rel = ruta.relative_to(REPO_ROOT).as_posix()
        hallazgos.extend(_buscar_consumo_plotly_en_codigo(ruta.read_text(encoding="utf-8"), rel))
    assert hallazgos == [], f"Consumidor o import de Plotly detectado en sky_claw/: {hallazgos}"


def test_pkg02c_sky_claw_spec_excluye_plotly_antes_de_toc_y_preserva_recursos_nicegui() -> None:
    """Ejecuta el filtrado real de sky_claw.spec y demuestra que quitar datas o pure hace fallar el invariante."""
    spec = SPEC_PATH.read_text(encoding="utf-8")
    assert '"nicegui.elements.plotly"' in spec
    assert '"nicegui/elements/plotly/"' in spec

    pos_filtro = spec.index("nicegui/elements/plotly/")
    pos_toc = spec.index("SKYCLAW_EXPORT_ANALYSIS_TOC")
    pos_exe = spec.index("exe = EXE(")
    assert pos_filtro < pos_toc < pos_exe, (
        "El filtro de Plotly debe ejecutarse antes de exportar el TOC y construir el EXE"
    )

    # 1. Spec real: ambos filtros activos -> PASS y preserva entradas ajenas a Plotly
    datas_filtradas, pure_filtrados = _ejecutar_spec_con_analysis_simulado(spec)
    dest_datas = [d[0] for d in datas_filtradas]
    mod_pure = [p[0] for p in pure_filtrados]

    assert not any("nicegui/elements/plotly" in d.replace("\\", "/").lower() for d in dest_datas)
    assert not any(m.lower().startswith("nicegui.elements.plotly") for m in mod_pure)
    assert "nicegui/static/quasar.umd.prod.js" in dest_datas
    assert "nicegui/static/vue.esm-browser.prod.js" in dest_datas
    assert "nicegui/elements/echart/dist/index.js" in dest_datas
    assert "sky_claw/legal/licenses/third_party/texts/vendored_plotly_js_3.1.1_LICENSE_8c45d9eaf50c.txt" in dest_datas
    assert "nicegui.elements.echart" in mod_pure
    assert "nicegui.elements.codemirror" in mod_pure

    # 2. Mutación discriminante: quitar solo el filtro de recursos (a.datas) debe dejar recursos Plotly (FAIL)
    spec_sin_filtro_datas, reemplazos_datas = re.subn(
        r"^a\.datas\s*=.*$",
        "a.datas = a.datas  # mutado: sin filtro de recursos",
        spec,
        flags=re.MULTILINE,
    )
    assert reemplazos_datas == 1
    datas_mut, pure_mut = _ejecutar_spec_con_analysis_simulado(spec_sin_filtro_datas)
    assert any("nicegui/elements/plotly" in d[0].replace("\\", "/").lower() for d in datas_mut)
    assert not any(p[0].lower().startswith("nicegui.elements.plotly") for p in pure_mut)

    # 3. Mutación discriminante: quitar solo el filtro de módulos (a.pure) debe dejar módulos Plotly (FAIL)
    spec_sin_filtro_pure, reemplazos_pure = re.subn(
        r"^a\.pure\s*=\s*\[.*?^\]",
        "a.pure = a.pure  # mutado: sin filtro de módulos",
        spec,
        flags=re.MULTILINE | re.DOTALL,
    )
    assert reemplazos_pure == 1
    datas_mut2, pure_mut2 = _ejecutar_spec_con_analysis_simulado(spec_sin_filtro_pure)
    assert not any("nicegui/elements/plotly" in d[0].replace("\\", "/").lower() for d in datas_mut2)
    assert any(p[0].lower().startswith("nicegui.elements.plotly") for p in pure_mut2)

    # 4. Fail-closed: si falta el límite del tramo de filtrado en el spec, debe fallar con mensaje claro
    with pytest.raises(AssertionError, match="No se encontró el límite"):
        _extraer_tramo_filtrado_plotly(spec.replace("# PR-LIC-03B (B04/B13):", "# limite_removido"))


def test_pkg02c_negativo_reaparicion_de_modulo_o_recurso_plotly_en_inventario_falla() -> None:
    """AAA negativo: con formato real (entries + name), reaparición o inventario ausente/malformado/vacío falla."""
    # Arrange: formato real de inventory.json usando 'name'
    inventario_contaminado = {
        "schema_version": 1,
        "entries": [
            {"container": "CArchive", "name": "nicegui/static/vue.esm-browser.prod.js"},
            {
                "container": "CArchive",
                "name": "sky_claw/legal/licenses/third_party/texts/vendored_plotly_js_3.1.1_LICENSE_8c45d9eaf50c.txt",
            },
            {"container": "CArchive", "name": "nicegui/elements/plotly/dist/index.js"},
            {"container": "PYZ:PYZ.pyz", "name": "nicegui.elements.plotly"},
            {"container": "PYZ:PYZ.pyz", "name": "nicegui.elements.plotly.plotly"},
        ],
    }

    # Act
    errores = validar_exclusion_plotly_en_inventario(inventario_contaminado)

    # Assert
    assert len(errores) == 3
    assert any("Recurso Plotly prohibido" in e and "nicegui/elements/plotly/dist/index.js" in e for e in errores)
    assert any("Módulo Python Plotly prohibido" in e and "nicegui.elements.plotly" in e for e in errores)
    assert not any("vendored_plotly_js_3.1.1_LICENSE" in e for e in errores)
    assert not any("vue.esm-browser.prod.js" in e for e in errores)


@pytest.mark.parametrize(
    "inventario_invalido",
    [
        None,
        "no-es-dict",
        {},
        {"entries": "no-es-lista"},
        {"entries": []},
        {"entries": ["entrada-no-dict"]},
        {"entries": [{"container": "CArchive"}]},
    ],
)
def test_pkg02c_negativo_inventario_ausente_malformado_o_vacio_falla(inventario_invalido: Any) -> None:
    """AAA negativo: un inventory.json ausente, malformado o vacío produce error explícito."""
    errores = validar_exclusion_plotly_en_inventario(inventario_invalido)
    assert len(errores) >= 1


def _legal_copyright_del_spec() -> str:
    """Devuelve el valor literal de ``StringStruct("LegalCopyright", ...)`` en ``sky_claw.spec`` (por AST)."""
    import ast

    arbol = ast.parse((REPO_ROOT / "sky_claw.spec").read_text(encoding="utf-8"))
    valores = [
        nodo.args[1].value
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call)
        and getattr(nodo.func, "id", None) == "StringStruct"
        and len(nodo.args) == 2
        and isinstance(nodo.args[0], ast.Constant)
        and nodo.args[0].value == "LegalCopyright"
        and isinstance(nodo.args[1], ast.Constant)
    ]
    assert len(valores) == 1, f"se esperaba un único LegalCopyright literal en sky_claw.spec, hay {len(valores)}"
    return str(valores[0])


def test_lic06_contrato_licencia_gpl3_coherente_en_repo() -> None:
    """Ancla PR-LIC-06: toda superficie que declara la licencia dice lo mismo.

    LICENSE, pyproject.toml, README.md, THIRD_PARTY_NOTICES.md y el recurso de versión que
    ``sky_claw.spec`` incrusta en ``SkyClawApp.exe`` (Propiedades → Detalles en Windows).
    El spec quedó afuera de la migración MIT → GPL y siguió diciendo «MIT License»: por eso
    está acá.
    """
    import tomllib

    lic_txt = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "GNU GENERAL PUBLIC LICENSE" in lic_txt
    assert "Version 3, 29 June 2007" in lic_txt
    assert "MIT License" not in lic_txt

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    assert project.get("license") == "GPL-3.0-or-later AND GPL-3.0-only"
    assert "LICENSE" in project.get("license-files", [])
    build_reqs = pyproject["build-system"]["requires"]
    assert any(r.startswith("hatchling>=1.27") for r in build_reqs)

    readme_txt = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "GPL-3.0-or-later" in readme_txt
    assert "GPL-3.0-only" in readme_txt
    assert "License-MIT" not in readme_txt
    # El «only» alcanza a toda distribución que lleve la transcripción, no solo al .exe.
    assert "wheel" in readme_txt
    assert "sdist" in readme_txt

    # Metadatos del ejecutable: el campo LegalCopyright es lo que ve el usuario final en Windows.
    copyright_exe = _legal_copyright_del_spec()
    assert "GPL-3.0-only" in copyright_exe
    assert "Copyright" in copyright_exe
    assert "MIT" not in copyright_exe

    notices_txt = NOTICES_PATH.read_text(encoding="utf-8")
    assert "System Library Exception" in notices_txt
    assert "GPLv3 §1" in notices_txt
    assert "ucrtbase.dll" in notices_txt
    assert "VCRUNTIME140.dll" in notices_txt
    assert "`GPL_MIGRATION_HOLD` remain **ACTIVE**" not in notices_txt
    assert "`RELEASE_PUBLICATION_HOLD` remains **ACTIVE**" not in notices_txt
    assert "`RELEASE_PUBLICATION_HOLD` is **CLOSED**" in notices_txt
    assert "PR-LIC-07" in notices_txt


#: Afirmaciones de que la licencia PROPIA de Sky-Claw es MIT. Las menciones de terceros («texconv MIT»,
#: «yyjson (MIT)», expresiones SPDX del manifiesto) no matchean.
_AFIRMACION_MIT_PROPIA = re.compile(
    r"sky[-_ ]?claw\W{0,3}(?:\(\W?MIT\b|es\s+MIT\b|is\s+MIT\b)"
    r"|sky[-_ ]?claw[-_]MIT\b"
    r"|\bproyecto\s+MIT\b"
    r"|\bde\s+\W?MIT\W?\s+a\s+\W?GPL"
    r"|SPDX-License-Identifier:\s*MIT\b",
    re.IGNORECASE,
)

#: Únicas menciones admitidas (igualdad con multiplicidad): registros fechados de antes de PR-LIC-06 o
#: que describen la migración. Una afirmación vigente nueva rompe el test, y corregir una de estas
#: obliga a sacarla de la lista.
_MENCIONES_MIT_PROPIAS_HISTORICAS = sorted(
    [
        ("CHANGELOG.md", "de `MIT` a `GPL"),
        ("docs/adr/0013-clean-room-native-parallax.md", "Sky-Claw (MIT"),
        ("docs/design/research/2026-09-21-native-parallax-battle/30_architect_b_hibrida.md", "Sky-Claw (MIT"),
        ("docs/design/research/2026-09-21-native-parallax-battle/40_critica_cruzada.md", "proyecto MIT"),
        ("docs/pending_ooda_status.md", "de `MIT` a `GPL"),
        # Nombre de un ZIP ya entregado, en el informe fechado de ese RC.
        ("docs/validation/2026-11-07_etapa6_wb_sidecar/18-release-candidate-report.md", "SkyClaw-MIT"),
    ]
)

#: Fuera del barrido: los textos verbatim de terceros; las dos secciones en cuarentena de CLEAN_ROOM.md,
#: que no se leen (un fallo citaría su contenido en el log); y este archivo, que contiene la lista.
_EXCLUIDOS_DEL_BARRIDO_MIT = frozenset(
    {
        "docs/design/plans/2026-08-19-pre-lod-material-pipeline-v3.md",
        "docs/design/research/2026-09-19-pre-lod-material-p0-evidence.md",
        "tests/test_third_party_notices_invariant.py",
    }
)


def test_ningun_archivo_trackeado_afirma_que_sky_claw_es_mit() -> None:
    """Barre todos los archivos trackeados: la licencia propia es GPL, no MIT (residuos de PR-LIC-06).

    Así quedaron ``tools_installer.py`` («Sky-Claw es MIT») y la guía de recombinación LGPL
    («código fuente de Sky-Claw (`MIT`…»), que se distribuye dentro del paquete de cumplimiento.
    """
    if not (REPO_ROOT / ".git").exists():
        pytest.skip("distribución sin .git: no hay árbol trackeado que barrer")
    proc = subprocess.run(["git", "-C", str(REPO_ROOT), "ls-files", "-z"], capture_output=True, check=False, timeout=60)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    rutas = [r for r in proc.stdout.decode("utf-8").split("\0") if r]
    assert len(rutas) > 1000, f"git ls-files devolvió un árbol sospechosamente chico: {len(rutas)}"

    encontradas = sorted(
        (rel, coincidencia.group(0))
        for rel in rutas
        if rel not in _EXCLUIDOS_DEL_BARRIDO_MIT
        and not rel.startswith("licenses/third_party/texts/")
        and (REPO_ROOT / rel).is_file()
        for coincidencia in _AFIRMACION_MIT_PROPIA.finditer(
            (REPO_ROOT / rel).read_bytes().decode("utf-8", errors="replace")
        )
    )

    assert encontradas == _MENCIONES_MIT_PROPIAS_HISTORICAS


def test_ningun_modulo_propio_se_presenta_como_mit() -> None:
    """Ningún docstring de módulo trackeado se declara MIT: el código propio es GPL.

    El barrido por nombre de arriba no ve «Este módulo es MIT» ni «Contrato MIT del export…», que fue como
    entraron las etiquetas de WB315. El MIT de terceros va en sus avisos, no en la cabecera de un módulo propio.
    """
    if not (REPO_ROOT / ".git").exists():
        pytest.skip("distribución sin .git: no hay árbol trackeado que barrer")
    proc = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "-z", "*.py"], capture_output=True, check=True, timeout=60
    )
    modulos = [r for r in proc.stdout.decode("utf-8").split("\0") if r and (REPO_ROOT / r).is_file()]
    assert len(modulos) > 1000, f"git ls-files devolvió un árbol sospechosamente chico: {len(modulos)}"

    se_declaran_mit = []
    for rel in modulos:
        codigo = (REPO_ROOT / rel).read_text(encoding="utf-8-sig")
        if "MIT" in codigo and re.search(r"\bMIT\b", ast.get_docstring(ast.parse(codigo)) or ""):
            se_declaran_mit.append(rel)

    assert se_declaran_mit == []


_REGLA_AUTO_PARALLAX = REPO_ROOT / "sky_claw" / "local" / "assets" / "auto_parallax_regla.py"
_ENLACE_AL_COMMIT_DE_AUTO_PARALLAX = re.compile(
    r"https://github\.com/doodlum/skyrim-auto-parallax/blob/(?P<commit>[0-9a-f]{40})/src/XSEPlugin\.cpp"
)


def test_auto_parallax_regla_fija_el_commit_del_original_sin_cambiar_licencia_ni_sumar_copyright() -> None:
    """La transcripción GPL-3.0-only apunta al commit exacto del que sale, no a una rama que se mueve.

    El SHA-256 del docstring se verificó contra los bytes crudos de ``src/XSEPlugin.cpp`` en ese commit; el
    enlace tiene que llevar los 40 caracteres del hash. El original no trae copyright, así que la atribución
    tampoco lo agrega.
    """
    # Arrange
    texto = _REGLA_AUTO_PARALLAX.read_text(encoding="utf-8")
    lineas = texto.splitlines()
    cabecera = texto.split('"""', 2)[:2]  # comentarios iniciales + docstring del módulo

    # Act
    enlaces = _ENLACE_AL_COMMIT_DE_AUTO_PARALLAX.findall("".join(cabecera))

    # Assert
    assert lineas[0] == "# SPDX-License-Identifier: GPL-3.0-only"
    assert enlaces, "la atribución debe enlazar src/XSEPlugin.cpp en un commit de 40 caracteres hex"
    assert len(set(enlaces)) == 1, f"la atribución nombra commits distintos: {sorted(set(enlaces))}"
    assert "copyright" not in "".join(cabecera).lower()


# ── Geometría de íconos de terceros incrustada en la GUI (Lucide ISC / Feather MIT) ──

ICONS_PATH = REPO_ROOT / "sky_claw" / "app" / "gui" / "icons.py"

_TEXTO_LUCIDE = "licenses/third_party/texts/icons_lucide-static_0.565.0_LICENSE_668dcc528034.txt"
_TEXTO_FEATHER = "licenses/third_party/texts/icons_feather-icons_4.29.2_LICENSE_308028e93fcf.txt"

#: Componentes del manifiesto para la geometría SVG copiada de sets de íconos (igualdad literal del
#: componente entero). No son ``vendored_frontend_asset``: no viajan como paquete sino como strings
#: dentro del código propio, que va en el wheel, el sdist y ambos ``.exe``.
_COMPONENTES_DE_ICONOS_ESPERADOS: dict[str, dict[str, Any]] = {
    "icons:lucide": {
        "component_id": "icons:lucide",
        "name": "lucide-static",
        "version": "0.565.0",
        "type": "embedded_svg_icons",
        "profiles": ["base", "native-parallax"],
        "license_declared": "ISC",
        # El LICENSE de Lucide deja las porciones derivadas de Feather bajo MIT y trae ese texto.
        "license_concluded": "ISC AND MIT",
        "source_obligation": "NO",
        "evidence_status": "VERIFIED_PRIMARY_SOURCE",
        "compliance_status": "REQUIRES_NOTICE_PACKAGING",
        "remediation_phase": "LIC-AUDIT-2026-12",
        "unresolved_questions": "",
        "license_documents": [_TEXTO_LUCIDE],
        "document_coverage": "FULL_TEXT_VERIFIED",
    },
    "icons:feather": {
        "component_id": "icons:feather",
        "name": "feather-icons",
        "version": "4.29.2",
        "type": "embedded_svg_icons",
        "profiles": ["base", "native-parallax"],
        "license_declared": "MIT",
        "license_concluded": "MIT",
        "source_obligation": "NO",
        "evidence_status": "VERIFIED_PRIMARY_SOURCE",
        "compliance_status": "REQUIRES_NOTICE_PACKAGING",
        "remediation_phase": "LIC-AUDIT-2026-12",
        "unresolved_questions": "",
        "license_documents": [_TEXTO_FEATHER],
        "document_coverage": "FULL_TEXT_VERIFIED",
    },
}

#: Frases que distinguen el texto íntegro de cada licencia; el copyright va incluido porque ISC y MIT
#: exigen conservar el aviso, no solo el permiso.
_FRASES_DEL_TEXTO_DE_ICONOS: dict[str, tuple[str, ...]] = {
    _TEXTO_LUCIDE: (
        "ISC License",
        "All other copyright (c) for Lucide are held by Lucide Contributors",
        "The MIT License (MIT) (for portions derived from Feather)",
        "Copyright (c) 2013-2026 Cole Bemis",
    ),
    _TEXTO_FEATHER: (
        "The MIT License (MIT)",
        "Copyright (c) 2013-2023 Cole Bemis",
    ),
}

#: Constantes de ``icons.py`` cuyo valor es un SVG inline (igualdad literal), según su procedencia: las que
#: copian geometría de Lucide (``lock`` y ``lock-open`` son, además, porciones de Feather) y los dibujos
#: propios de la pantalla de arranque. La §8 del aviso nombra cada una del lado que le toca.
_CONSTANTES_SVG_DE_TERCEROS = frozenset(
    {"_ICON_ROCKET", "_ICON_SHIELD_CHECK", "_ICON_SWORDS", "_ICON_LOCK", "_ICON_UNLOCK"}
)
_CONSTANTES_SVG_PROPIAS = frozenset(
    {"_ICON_ETAPA_LISTA", "_ICON_ETAPA_EN_CURSO", "_ICON_ETAPA_PENDIENTE", "_ICON_ALERTA"}
)
_INICIO_DE_LOS_DIBUJOS_PROPIOS = "The remaining inline SVGs are Sky-Claw's own drawings:"

#: SVG en archivos independientes o inline (``<svg`` crudo o ``%3Csvg`` en un data URI) por archivo trackeado bajo
#: ``sky_claw/``, que es lo que viaja en el wheel y en ambos ``.exe``. Igualdad literal: un SVG nuevo
#: rompe el test hasta que se decide su procedencia. Si copia geometría de Lucide o Feather, se nombra
#: en la §8 de THIRD_PARTY_NOTICES.md y su archivo entra en ``_ARCHIVOS_CON_GEOMETRIA_DE_TERCEROS``;
#: si es un dibujo propio, alcanza con actualizar el conteo.
_SITIOS_SVG_POR_ARCHIVO: dict[str, int] = {
    # Hielo y fuego: dibujos propios en archivos SVG, documentados en la §8 del aviso.
    "sky_claw/app/gui/assets/dragon_hielo.svg": 1,
    "sky_claw/app/gui/assets/esquina.svg": 1,
    "sky_claw/app/gui/assets/medallas.svg": 1,
    # Las cinco constantes _ICON_* de Lucide / Feather y las cuatro propias de la pantalla de arranque.
    "sky_claw/app/gui/icons.py": 9,
    # Renderer de EMBLEMAS: once dibujos propios y cuatro generados por el propietario (§7 del aviso).
    "sky_claw/app/gui/ornaments.py": 1,
    # Los rombos del divisor en mask y -webkit-mask y las once texturas de :root (propios).
    "sky_claw/app/gui/styles.css": 13,
    # Marca, pictogramas y panorama propios de Enterprise.
    "sky_claw/app/gui/views/enterprise.py": 3,
    # Renderer de _NAV, lupa del buscador, engranaje y botón de enviar (Feather / Lucide).
    "sky_claw/app/gui/views/forge_dashboard.py": 4,
}

#: Emblemas de ``ornaments.EMBLEMAS`` según su origen (igualdad literal). El renderer es un solo ``<svg``, así que
#: el conteo por archivo no ve un dibujo nuevo. Los que generó el propietario con IA se nombran en la §7 del aviso.
_EMBLEMAS_GENERADOS_POR_EL_PROPIETARIO = frozenset({"cofre", "cuervo", "pandora", "wrye_bash"})
_EMBLEMAS_PROPIOS = frozenset(
    {
        "bodyslide",
        "community_shaders",
        "conflicts",
        "dyndolod",
        "loot",
        "martillo",
        "mods",
        "pending",
        "skse",
        "space",
        "xedit",
    }
)

#: Archivos con geometría copiada de Lucide o Feather (igualdad con los que nombran esos sets).
_ARCHIVOS_CON_GEOMETRIA_DE_TERCEROS = frozenset(
    {
        "sky_claw/app/gui/icons.py",
        "sky_claw/app/gui/views/forge_dashboard.py",
    }
)

_SITIO_SVG = re.compile(rb"<svg\b|%3Csvg\b", re.IGNORECASE)
_MENCION_DE_SET_DE_ICONOS = re.compile(rb"\b(?:lucide|feather)\b", re.IGNORECASE)


def _seccion_de_iconos_de_notices() -> str:
    texto = NOTICES_PATH.read_text(encoding="utf-8")
    seccion = re.search(r"^## 8\. Embedded GUI Icon Geometry.*?(?=^## |\Z)", texto, re.MULTILINE | re.DOTALL)
    assert seccion is not None, "THIRD_PARTY_NOTICES.md no tiene la §8 de geometría de íconos"
    return seccion.group(0)


def _contenido_de_archivos_trackeados(prefijo: str) -> dict[str, bytes]:
    """Bytes de cada archivo trackeado bajo ``prefijo``: la enumeración sale de git, no de una lista."""
    if not (REPO_ROOT / ".git").exists():
        pytest.skip("distribución sin .git: no hay árbol trackeado que enumerar")
    proc = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "-z", "--", prefijo],
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    rutas = [r for r in proc.stdout.decode("utf-8").split("\0") if r]
    assert len(rutas) > 100, f"git ls-files devolvió un árbol sospechosamente chico bajo {prefijo}: {len(rutas)}"
    return {rel: (REPO_ROOT / rel).read_bytes() for rel in rutas if (REPO_ROOT / rel).is_file()}


def test_geometria_de_lucide_y_feather_declarada_con_texto_integro_en_el_manifiesto() -> None:
    """Los íconos copiados de Lucide (ISC) y Feather (MIT) tienen componente, texto íntegro y aviso."""
    manifiesto = _cargar_manifiesto()
    docs_por_ruta = {d["path"]: d for d in manifiesto["documents"]}
    seccion = _seccion_de_iconos_de_notices()

    iconos = {c["component_id"]: c for c in manifiesto["components"] if c["type"] == "embedded_svg_icons"}

    assert iconos == _COMPONENTES_DE_ICONOS_ESPERADOS
    for cid, comp in iconos.items():
        for ruta in comp["license_documents"]:
            assert docs_por_ruta[ruta]["referenced_by"] == [cid]
            assert f"`{ruta}`" in seccion, f"la §8 no nombra el texto de {cid}: {ruta}"
            texto = (REPO_ROOT / ruta).read_text(encoding="utf-8")
            faltantes = [f for f in _FRASES_DEL_TEXTO_DE_ICONOS[ruta] if f not in texto]
            assert not faltantes, f"{ruta} no es el texto íntegro esperado; faltan: {faltantes}"


def test_constantes_svg_de_icons_py_congeladas_y_nombradas_en_notices() -> None:
    """Toda constante de ``icons.py`` con un SVG está congelada y la §8 la nombra según su procedencia."""
    arbol = ast.parse(ICONS_PATH.read_text(encoding="utf-8"))
    constantes: set[str] = set()
    for nodo in arbol.body:
        if isinstance(nodo, ast.Assign):
            destinos, valor = list(nodo.targets), nodo.value
        elif isinstance(nodo, ast.AnnAssign) and nodo.value is not None:
            destinos, valor = [nodo.target], nodo.value
        else:
            continue
        literales = [n.value for n in ast.walk(valor) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        if any(_SITIO_SVG.search(lit.encode("utf-8")) for lit in literales):
            constantes.update(d.id for d in destinos if isinstance(d, ast.Name))

    de_terceros, corte, propios = _seccion_de_iconos_de_notices().partition(_INICIO_DE_LOS_DIBUJOS_PROPIOS)

    assert corte, "la §8 ya no separa los dibujos propios de la geometría de terceros"
    assert constantes == _CONSTANTES_SVG_DE_TERCEROS | _CONSTANTES_SVG_PROPIAS
    assert {c for c in constantes if f"`{c}`" in de_terceros} == _CONSTANTES_SVG_DE_TERCEROS
    assert {c for c in constantes if f"`{c}`" in propios} == _CONSTANTES_SVG_PROPIAS


def test_sitios_svg_de_lo_que_se_distribuye_enumerados_por_archivo() -> None:
    """Cada SVG que viaja en el paquete está contado: uno nuevo obliga a declarar su procedencia."""
    contenidos = _contenido_de_archivos_trackeados("sky_claw")

    encontrados = {rel: len(_SITIO_SVG.findall(datos)) for rel, datos in contenidos.items()}

    assert {rel: n for rel, n in encontrados.items() if n} == _SITIOS_SVG_POR_ARCHIVO


def test_emblemas_del_panel_enumerados_por_origen() -> None:
    """Cada dibujo de ``EMBLEMAS`` tiene su origen decidido y la §7 nombra exactamente los generados con IA."""
    from sky_claw.app.gui.ornaments import EMBLEMAS

    (declaracion,) = [
        linea
        for linea in NOTICES_PATH.read_text(encoding="utf-8").splitlines()
        if "`sky_claw/app/gui/ornaments.py`" in linea and "OWNER_DECLARED_AI_ORIGIN" in linea
    ]

    assert set(EMBLEMAS) == _EMBLEMAS_GENERADOS_POR_EL_PROPIETARIO | _EMBLEMAS_PROPIOS
    assert {clave for clave in EMBLEMAS if f"`{clave}`" in declaracion} == _EMBLEMAS_GENERADOS_POR_EL_PROPIETARIO


def test_archivos_con_geometria_de_lucide_o_feather_nombrados_en_notices() -> None:
    """Los archivos que nombran Lucide o Feather son exactamente los que la §8 del aviso atribuye."""
    contenidos = _contenido_de_archivos_trackeados("sky_claw")
    seccion = _seccion_de_iconos_de_notices()

    mencionan = {rel for rel, datos in contenidos.items() if _MENCION_DE_SET_DE_ICONOS.search(datos)}

    assert mencionan == _ARCHIVOS_CON_GEOMETRIA_DE_TERCEROS
    assert _ARCHIVOS_CON_GEOMETRIA_DE_TERCEROS.issubset(_SITIOS_SVG_POR_ARCHIVO)
    sin_aviso = sorted(rel for rel in _ARCHIVOS_CON_GEOMETRIA_DE_TERCEROS if f"`{rel}`" not in seccion)
    assert not sin_aviso, f"archivos con geometría de terceros que la §8 no nombra: {sin_aviso}"


def test_encabezado_de_notices_nombra_las_cuatro_superficies_de_distribucion() -> None:
    """El encabezado dice dónde viaja la carga legal y que el «only» alcanza a toda distribución.

    Antes solo nombraba ``SkyClawApp.exe``: ni el ejecutable ``native-parallax`` ni el wheel, que también
    llevan ``sky_claw/legal/`` y la transcripción ``GPL-3.0-only``.
    """
    texto = NOTICES_PATH.read_text(encoding="utf-8")
    encabezado = texto.split("\n## 1.", 1)[0]
    oraciones = re.split(r"(?<=\.)\s+", encabezado)

    oraciones_only = [o for o in oraciones if "**`GPL-3.0-only`**" in o]

    for requerido in ("`sky_claw/legal/`", "`LICENSE`", "--export-licenses", "`SkyClawApp-native-parallax.exe`"):
        assert requerido in encabezado, f"el encabezado no menciona {requerido}"
    assert len(oraciones_only) == 1, f"se esperaba una sola oración con el «only»: {oraciones_only}"
    for superficie in ("`SkyClawApp.exe`", "`SkyClawApp-native-parallax.exe`", "wheel", "sdist"):
        assert superficie in oraciones_only[0], f"la oración del «only» no alcanza a {superficie}"
