"""Empaquetador y verificador del paquete acompañante de fuentes copyleft (PR-LIC-02).

Implementa la Alternativa A + D1 aprobada para conservar ``SkyClawApp.exe`` en formato
PyInstaller ``onefile`` junto con un paquete acompañante trazable
(``SkyClawApp-<version>-<profile>-compliance-sources.zip``) que contiene:
- Fuentes correspondientes (``sdist`` verificados contra hashes del lock y ``PKG-INFO``)
  de las 5 bibliotecas LGPL-2.1-or-later y las 4 bibliotecas MPL-2.0 / compuestas.
- Snapshot inmutable del código y recetas de build de Sky-Claw del commit exacto
  (``git archive``), del cual se extraen también la guía, ``recombinar_lgpl.py``,
  avisos, manifiesto PR-LIC-01, textos de licencia y locks (una sola identidad fuente).
- Validación estricta del EXE real y de los 6 artefactos ``03B`` schema 2 registrados
  en ``build_manifest.json`` (B02-06).
- Contrato único de verificación importado desde ``scripts/recombinar_lgpl.py`` (B02-07).

Separa explícitamente la validez técnica (``technical_bundle_valid``) de la certificación
jurídica (``legal_certification = False``, ``public_distribution_satisfied = False``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
import zipfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Permitir ejecución tanto como `python scripts/empaquetar_fuentes_copyleft.py` como módulo `scripts.*`
if __package__ in (None, ""):
    _SCRIPTS_DIR = Path(__file__).resolve().parent
    if str(_SCRIPTS_DIR.parent) not in sys.path:
        sys.path.insert(0, str(_SCRIPTS_DIR.parent))

from scripts.build_controlado import aprueba_gate_de_release, entorno_git_fuentes
from scripts.recombinar_lgpl import (
    COMPONENTES_COPYLEFT_BASE,
    SCHEMA_VERSION,
    RecombinacionError,
    cargar_json_estricto,
    es_int_estricto,
    normalizar_pep503,
    sha256_archivo,
    validar_archivo_comprimido_seguro,
    verificar_paquete_cumplimiento,
    verificar_sin_reparse_en_cadena,
)
from scripts.runtime_windows import es_runtime_windows
from scripts.verificar_entrega import RUTAS_FUENTE, verificar_archivo_fuentes

#: Bloqueantes legales retenidos en compliance_manifest.json.
#: B-LIC02-03, PR-LIC-04:mo2_pyqt6_boundary y SEPARATE:auto_parallax_regla resueltos en PR-LIC-05;
#: PR-LIC-04:9_frontend_pending_documentary_evidence cerrado tras PKG-02C (17/17 FULL_TEXT_VERIFIED).
RETAINED_LEGAL_BLOCKERS: tuple[str, ...] = ()

# Catálogo enriquecido con metadatos de trazabilidad documental (coincide 1:1 con COMPONENTES_COPYLEFT_BASE)
COMPONENTES_COPYLEFT_REQUERIDOS: dict[str, dict[str, Any]] = {
    "py7zr": {
        **COMPONENTES_COPYLEFT_BASE["py7zr"],
        "archivos_cubiertos": "sdist completo (pure Python)",
        "correspondencia": "1:1 wheel pure Python ↔ sdist",
        "avisos_vendorizados": None,
    },
    "multivolumefile": {
        **COMPONENTES_COPYLEFT_BASE["multivolumefile"],
        "archivos_cubiertos": "sdist completo (pure Python)",
        "correspondencia": "1:1 wheel pure Python ↔ sdist",
        "avisos_vendorizados": None,
    },
    "pybcj": {
        **COMPONENTES_COPYLEFT_BASE["pybcj"],
        "archivos_cubiertos": "sdist completo (extensión C bcj/_bcj.pyd)",
        "correspondencia": "compilación C MSVC cp311-win_amd64 verificada en cierre nativo",
        "avisos_vendorizados": None,
    },
    "inflate64": {
        **COMPONENTES_COPYLEFT_BASE["inflate64"],
        "archivos_cubiertos": "sdist completo (extensión C inflate64/_inflate64.pyd)",
        "correspondencia": "compilación C MSVC cp311-win_amd64 verificada en cierre nativo",
        "avisos_vendorizados": "docs/LICENSES.txt (zlib/libdeflate)",
    },
    "pyppmd": {
        **COMPONENTES_COPYLEFT_BASE["pyppmd"],
        "archivos_cubiertos": "sdist completo (extensión C pyppmd/c/_ppmd.pyd)",
        "correspondencia": "compilación C MSVC cp311-win_amd64 verificada en cierre nativo",
        "avisos_vendorizados": "docs/license_notices.rst (PPMd/7-Zip)",
    },
    "bidict": {
        **COMPONENTES_COPYLEFT_BASE["bidict"],
        "archivos_cubiertos": "sdist completo (MPL-2.0)",
        "correspondencia": "1:1 wheel pure Python ↔ sdist",
        "avisos_vendorizados": None,
    },
    "certifi": {
        **COMPONENTES_COPYLEFT_BASE["certifi"],
        "archivos_cubiertos": "sdist completo (bundle CA cacert.pem MPL-2.0)",
        "correspondencia": "1:1 wheel pure Python ↔ sdist",
        "avisos_vendorizados": None,
    },
    "grpcio": {
        **COMPONENTES_COPYLEFT_BASE["grpcio"],
        "archivos_cubiertos": "sdist completo (incluye roots.pem MPL-2.0 y componentes third_party)",
        "correspondencia": "sdist oficial completo verificado en Fase A/A-bis",
        "avisos_vendorizados": "LICENSE + NOTICE + third_party/*",
    },
    "meteorjson": {
        **COMPONENTES_COPYLEFT_BASE["meteorjson"],
        "archivos_cubiertos": "sdist completo (incluye src/*.rs MPL-2.0/Apache-2.0 OR MIT y include/cargo vendorizado)",
        "correspondencia": "sdist oficial completo verificado contra requirements.lock",
        "avisos_vendorizados": "LICENSE-APACHE + LICENSE-MIT",
    },
}

_PERFIL_A_LOCK = {
    "base": "requirements.lock",
    "native-parallax": "requirements-native-parallax.lock",
}
_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_LOCK_PKG_RE = re.compile(r"^([A-Za-z0-9._-]+)==([A-Za-z0-9._+-]+)")
_LOCK_HASH_RE = re.compile(r"--hash=sha256:([0-9a-f]{64})")
_PREFIJOS_COPYLEFT = ("LGPL-", "GPL-", "AGPL-", "MPL-", "CDDL-", "EPL-", "EUPL-", "CC-BY-SA-")
_PERMISIVAS_OR_CONOCIDAS = frozenset({"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "Unlicense", "0BSD"})
_FORBIDDEN_DEST_SEGMENTS = frozenset({".git", ".venv", "skyrim", "mo2", "system32", "windows"})

_ARTEFACTOS_03B_OBLIGATORIOS: tuple[str, ...] = (
    "exe_sha256_json",
    "analysis_toc_json",
    "build_env_json",
    "inventory_json",
    "sbom_spdx_json",
    "reconciliation_report_json",
)


class EmpaquetadoCopyleftError(ValueError):
    """Error fail-closed durante el empaquetado o validación del paquete acompañante."""


# Alias internos por compatibilidad con tests existentes
_sha256_archivo = sha256_archivo
_normalizar_pep503 = normalizar_pep503


def validar_ruta_destino_exclusiva(ruta: Path, repo_root: Path, *, etiqueta: str = "out_dir") -> Path:
    """Exige directorio destino nuevo, seguro, fuera del repo y sin enlaces/reparse."""
    verificar_sin_reparse_en_cadena(ruta.parent, etiqueta=f"{etiqueta}.parent")
    if ruta.exists():
        raise EmpaquetadoCopyleftError(f"El destino {etiqueta} ya existe (salida exclusiva requerida): {ruta}")
    res = ruta.resolve()
    repo_res = repo_root.resolve()
    if res == repo_res or repo_res in res.parents:
        raise EmpaquetadoCopyleftError(f"El destino {etiqueta} no puede vivir dentro del repositorio: {res}")
    for parte in res.parts:
        if parte.lower() in _FORBIDDEN_DEST_SEGMENTS:
            raise EmpaquetadoCopyleftError(f"Segmento prohibido en {etiqueta}: {parte!r}")
    return res


def parsear_lockfile_texto(texto: str) -> dict[str, dict[str, Any]]:
    """Parsea un requirements*.lock (texto) con pines exactos y hashes SHA-256."""
    paquetes: dict[str, dict[str, Any]] = {}
    actual: str | None = None
    for linea in texto.splitlines():
        cruda = linea.strip()
        if not cruda or cruda.startswith("#"):
            continue
        m_pkg = _LOCK_PKG_RE.match(cruda)
        if m_pkg:
            actual = normalizar_pep503(m_pkg.group(1))
            paquetes[actual] = {"version": m_pkg.group(2), "hashes": set()}
        if actual:
            for h in _LOCK_HASH_RE.findall(cruda):
                paquetes[actual]["hashes"].add(h.lower())
    return paquetes


def parsear_lockfile(ruta: Path) -> dict[str, dict[str, Any]]:
    """Parsea un archivo requirements*.lock en disco."""
    return parsear_lockfile_texto(ruta.read_text(encoding="utf-8"))


def _clasificar_expresion_spdx(expr: str) -> str:
    """Clasifica una expresión SPDX para el censo AT-07 (copyleft, dual_or_permisivo, bootloader_build o permisivo)."""
    e = expr.strip()
    if not e or e.upper() in ("NOASSERTION", "NONE"):
        return "permisivo"
    if "PyInstaller-Bootloader-Exception" in e or "Bootloader-Exception" in e:
        return "bootloader_build"

    terminos_and = [t.strip() for t in e.split(" AND ")]
    tiene_copyleft_obligatorio = False
    tiene_or_permisivo = False
    for term in terminos_and:
        limpio = term
        while limpio.startswith("(") and limpio.endswith(")"):
            limpio = limpio[1:-1].strip()
        opciones_or = [op.strip() for op in limpio.split(" OR ")]
        if len(opciones_or) > 1 and any(op in _PERMISIVAS_OR_CONOCIDAS for op in opciones_or):
            if any(op.startswith(_PREFIJOS_COPYLEFT) for op in opciones_or):
                tiene_or_permisivo = True
            continue
        if any(op.startswith(_PREFIJOS_COPYLEFT) for op in opciones_or):
            tiene_copyleft_obligatorio = True

    if tiene_copyleft_obligatorio:
        return "copyleft"
    if tiene_or_permisivo:
        return "dual_or_permisivo"
    return "permisivo"


def censar_componentes_copyleft(
    manifiesto_terceros: Mapping[str, Any],
    lock_base_path: Path | str,
    lock_np_path: Path | str,
    *,
    locks_como_texto: bool = False,
) -> dict[str, Any]:
    """Censa todos los componentes copyleft desde manifest.json y ambos locks (AT-07)."""
    lock_base = (
        parsear_lockfile_texto(str(lock_base_path)) if locks_como_texto else parsear_lockfile(Path(lock_base_path))
    )
    lock_np = parsear_lockfile_texto(str(lock_np_path)) if locks_como_texto else parsear_lockfile(Path(lock_np_path))

    requeridos_detectados: set[str] = set()
    lgpl: list[str] = []
    mpl: list[str] = []
    duales_or: list[str] = []
    excepciones_build: list[str] = []
    no_cubiertos: list[str] = []
    errores: list[str] = []

    for comp in manifiesto_terceros.get("components", []):
        cid = str(comp.get("component_id", ""))
        nombre = normalizar_pep503(str(comp.get("name", "")))
        tipo = str(comp.get("type", ""))
        version = str(comp.get("version", ""))
        expr_concluded = str(comp.get("license_concluded") or "").strip()
        expr_declared = str(comp.get("license_declared") or "").strip()
        expr = expr_concluded or expr_declared
        if comp.get("status") == "excluded_not_redistributed":
            continue

        clase = _clasificar_expresion_spdx(expr)
        clase_decl = _clasificar_expresion_spdx(expr_declared)
        eleccion_permisiva_explicita = bool(expr_concluded) and expr_concluded.upper() != "NOASSERTION"
        if clase == "bootloader_build":
            excepciones_build.append(cid)
            continue
        if clase == "dual_or_permisivo" or (
            eleccion_permisiva_explicita and clase == "permisivo" and clase_decl == "dual_or_permisivo"
        ):
            duales_or.append(cid)
            continue
        if clase != "copyleft":
            continue

        if tipo != "pypi_package":
            if nombre not in COMPONENTES_COPYLEFT_REQUERIDOS:
                no_cubiertos.append(cid)
                errores.append(f"Componente copyleft no-PyPI no cubierto en catálogo: {cid} ({expr})")
            continue

        if nombre not in COMPONENTES_COPYLEFT_REQUERIDOS:
            no_cubiertos.append(cid)
            errores.append(
                f"Paquete PyPI copyleft no cubierto en COMPONENTES_COPYLEFT_REQUERIDOS: {nombre}=={version} ({expr})"
            )
            continue

        meta = COMPONENTES_COPYLEFT_REQUERIDOS[nombre]
        requeridos_detectados.add(nombre)
        if meta["grupo"] == "LGPL-2.1-or-later":
            lgpl.append(nombre)
        else:
            mpl.append(nombre)

        if version != meta["version"]:
            errores.append(f"Drift de versión en manifest.json para {nombre}: {version} != {meta['version']}")
        if expr != meta["licencia_concluida"]:
            errores.append(
                f"Drift de licencia en manifest.json para {nombre}: {expr!r} != {meta['licencia_concluida']!r}"
            )

        for etiqueta_lock, lock_data in (
            ("requirements.lock", lock_base),
            ("requirements-native-parallax.lock", lock_np),
        ):
            if nombre not in lock_data:
                errores.append(f"Paquete copyleft {nombre} ausente en {etiqueta_lock}")
            elif lock_data[nombre]["version"] != meta["version"]:
                errores.append(
                    f"Drift de versión en {etiqueta_lock} para {nombre}: "
                    f"{lock_data[nombre]['version']} != {meta['version']}"
                )

    faltantes_catalogo = sorted(set(COMPONENTES_COPYLEFT_REQUERIDOS) - requeridos_detectados)
    for fpkg in faltantes_catalogo:
        errores.append(f"Componente esperado en catálogo ausente o reclasificado en manifest.json: {fpkg}")

    return {
        "lgpl": sorted(lgpl),
        "mpl": sorted(mpl),
        "requeridos_en_paquete": sorted(requeridos_detectados),
        "duales_or_con_eleccion_permisiva": sorted(duales_or),
        "excepciones_bootloader_build": sorted(excepciones_build),
        "no_cubiertos": sorted(no_cubiertos),
        "errores": errores,
    }


def _cargar_json_03b_verificado(build_dir: Path, artifact_meta: Any, *, clave: str) -> dict[str, Any]:
    """Lee un artefacto JSON 03B desde build_dir verificando su SHA-256 contra build_manifest.json."""
    if not isinstance(artifact_meta, Mapping):
        raise EmpaquetadoCopyleftError(f"Falta metadato de artefacto 03B {clave} en build_manifest.json")
    rel_name = str(artifact_meta.get("path", ""))
    exp_sha = str(artifact_meta.get("sha256", ""))
    if not rel_name or "/" in rel_name or "\\" in rel_name or not _SHA256_RE.fullmatch(exp_sha):
        raise EmpaquetadoCopyleftError(f"Metadato inválido para artefacto 03B {clave}: {artifact_meta!r}")
    ruta = build_dir / rel_name
    if not ruta.is_file():
        raise EmpaquetadoCopyleftError(f"Falta archivo de evidencia 03B {clave}: {ruta}")
    verificar_sin_reparse_en_cadena(ruta, etiqueta=clave)
    act_sha, _ = sha256_archivo(ruta)
    if act_sha != exp_sha:
        raise EmpaquetadoCopyleftError(
            f"Artefacto 03B {clave} alterado o sustituido: disco={act_sha[:12]} != build_manifest={exp_sha[:12]}"
        )
    try:
        data = cargar_json_estricto(ruta.read_bytes())
    except RecombinacionError as exc:
        raise EmpaquetadoCopyleftError(f"JSON inválido en {clave}: {exc}") from exc
    if not isinstance(data, dict):
        raise EmpaquetadoCopyleftError(f"Artefacto 03B {clave} debe ser un objeto JSON")
    return data


def _derivar_evidencia_build_env(build_env: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Deriva versión, ABI real (.pyd vs pure Python) y hash de WHEEL desde build_env.json."""
    py_ver = str(build_env.get("python_version", ""))
    if not py_ver.startswith("3.11."):
        raise EmpaquetadoCopyleftError(f"build_env.json no corresponde a Python 3.11.x: {py_ver!r}")
    pkgs = build_env.get("packages")
    if not isinstance(pkgs, list):
        raise EmpaquetadoCopyleftError("build_env.json sin lista válida 'packages'")

    indice: dict[str, dict[str, Any]] = {}
    for p in pkgs:
        if not isinstance(p, Mapping):
            continue
        nom = normalizar_pep503(str(p.get("nombre", "")))
        if nom in COMPONENTES_COPYLEFT_REQUERIDOS:
            indice[nom] = dict(p)

    resultado: dict[str, dict[str, Any]] = {}
    for nom, meta in sorted(COMPONENTES_COPYLEFT_REQUERIDOS.items()):
        entry = indice.get(nom)
        if entry is None:
            raise EmpaquetadoCopyleftError(f"Componente copyleft {nom} ausente en build_env.json")
        if str(entry.get("version", "")) != meta["version"]:
            raise EmpaquetadoCopyleftError(
                f"Versión de {nom} en build_env.json ({entry.get('version')}) != {meta['version']}"
            )
        archivos_rec = entry.get("archivos_record", [])
        if not isinstance(archivos_rec, list) or not archivos_rec:
            raise EmpaquetadoCopyleftError(f"build_env.json sin archivos_record para {nom}")
        tiene_pyd = any(str(a).lower().endswith(".pyd") for a in archivos_rec)
        abi_real = "cp311-win_amd64" if tiene_pyd else "py3-none-any"
        abi_esperado = "py3-none-any" if meta["es_pure_python"] else "cp311-win_amd64"
        if abi_real != abi_esperado:
            raise EmpaquetadoCopyleftError(
                f"ABI derivada de build_env.json para {nom} ({abi_real}) != esperada ({abi_esperado})"
            )
        rec_hashes = entry.get("record_hashes", {})
        wheel_meta_sha = ""
        if isinstance(rec_hashes, Mapping):
            for k, v in rec_hashes.items():
                if str(k).endswith(".dist-info/WHEEL") and _SHA256_RE.fullmatch(str(v)):
                    wheel_meta_sha = str(v)
                    break
        resultado[nom] = {
            "distribution_abi": abi_real,
            "record_files_count": len(archivos_rec),
            "wheel_metadata_sha256": wheel_meta_sha,
        }
    return resultado


def validar_identidad_build(
    *,
    build_dir: Path,
    exe_path: Path,
    perfil: str,
    repo_root: Path,
) -> dict[str, Any]:
    """Valida EXE real y consistencia estricta de build_manifest schema 2 + los 6 artefactos 03B (B02-06)."""
    if perfil not in _PERFIL_A_LOCK:
        raise EmpaquetadoCopyleftError(f"Perfil no soportado: {perfil!r}")
    if not exe_path.is_file():
        raise EmpaquetadoCopyleftError(f"Ejecutable real no encontrado: {exe_path}")
    verificar_sin_reparse_en_cadena(exe_path, etiqueta="exe_path")
    exe_sha_real, exe_bytes_real = sha256_archivo(exe_path)

    bm_path = build_dir / "build_manifest.json"
    if not bm_path.is_file():
        raise EmpaquetadoCopyleftError(f"Falta build_manifest.json en {build_dir}")
    verificar_sin_reparse_en_cadena(bm_path, etiqueta="build_manifest.json")
    try:
        build_manifest = cargar_json_estricto(bm_path.read_bytes())
    except RecombinacionError as exc:
        raise EmpaquetadoCopyleftError(f"build_manifest.json inválido: {exc}") from exc

    if not isinstance(build_manifest, dict):
        raise EmpaquetadoCopyleftError("build_manifest.json debe ser un objeto JSON")
    if not es_int_estricto(build_manifest.get("schema_version")) or build_manifest.get("schema_version") != 2:
        raise EmpaquetadoCopyleftError(
            f"build_manifest.json requiere schema_version == 2: {build_manifest.get('schema_version')!r}"
        )
    if build_manifest.get("profile") != perfil:
        raise EmpaquetadoCopyleftError(
            f"Mezcla de perfiles: build_manifest={build_manifest.get('profile')!r} != {perfil!r}"
        )
    if build_manifest.get("build_mode") != "controlled_certifiable":
        raise EmpaquetadoCopyleftError(f"Modo de build no certificable: {build_manifest.get('build_mode')!r}")
    if build_manifest.get("smoke_passed") is not True:
        raise EmpaquetadoCopyleftError("build_manifest.json requiere smoke_passed=True")

    verdict = build_manifest.get("verdict")
    if not isinstance(verdict, Mapping):
        raise EmpaquetadoCopyleftError("Falta verdict en build_manifest.json")
    if verdict.get("technical_build_valid") is not True:
        raise EmpaquetadoCopyleftError("El build controlado 03B no tiene technical_build_valid=True")
    if verdict.get("certifiable_controlled_build") is not True:
        raise EmpaquetadoCopyleftError("El build controlado 03B no es certifiable_controlled_build=True")
    if not aprueba_gate_de_release(verdict):
        raise EmpaquetadoCopyleftError("El build no satisface el gate de publicación técnico y de licencias")
    if verdict.get("legal_certification") is not False:
        raise EmpaquetadoCopyleftError("verdict.legal_certification debe ser False")
    if verdict.get("source_mutated_during_build") is not False:
        raise EmpaquetadoCopyleftError("El árbol fuente mutó durante el build 03B")

    spdx_int = build_manifest.get("spdx_internal_validation")
    if not isinstance(spdx_int, Mapping) or spdx_int.get("passed") is not True:
        raise EmpaquetadoCopyleftError("spdx_internal_validation.passed debe ser True")

    # Validar identidad fuente pre_build vs post_build
    git_info = build_manifest.get("git")
    src_id = build_manifest.get("source_identity")
    if not isinstance(git_info, Mapping) or not isinstance(src_id, Mapping):
        raise EmpaquetadoCopyleftError("Faltan secciones git/source_identity en build_manifest.json")
    pre = src_id.get("pre_build")
    post = src_id.get("post_build")
    if not isinstance(pre, Mapping) or not isinstance(post, Mapping):
        raise EmpaquetadoCopyleftError("Faltan pre_build/post_build en source_identity")
    if src_id.get("mutated_during_build") is not False or src_id.get("certifiable_controlled_build") is not True:
        raise EmpaquetadoCopyleftError("source_identity inválido o mutado durante el build")

    commit = str(git_info.get("commit", ""))
    tree = str(git_info.get("tree", ""))
    if not _SHA1_RE.fullmatch(commit) or not _SHA1_RE.fullmatch(tree):
        raise EmpaquetadoCopyleftError(f"commit/tree SHA inválido en build_manifest: commit={commit!r} tree={tree!r}")
    if git_info.get("source_tree_clean") is not True or git_info.get("dirty_entries_count") != 0:
        raise EmpaquetadoCopyleftError("build_manifest declara árbol fuente sucio")
    if (
        pre.get("commit") != commit
        or post.get("commit") != commit
        or pre.get("tree") != tree
        or post.get("tree") != tree
        or pre.get("inputs_sha256") != post.get("inputs_sha256")
        or pre.get("source_tree_clean") is not True
        or post.get("source_tree_clean") is not True
    ):
        raise EmpaquetadoCopyleftError("Discrepancia entre source_identity.pre_build y post_build (commit/tree/inputs)")

    # Verificar EXE real contra build_manifest.artifacts.exe
    artifacts = build_manifest.get("artifacts")
    if not isinstance(artifacts, Mapping):
        raise EmpaquetadoCopyleftError("Falta sección artifacts en build_manifest.json")
    exe_info = artifacts.get("exe")
    if not isinstance(exe_info, Mapping):
        raise EmpaquetadoCopyleftError("Falta artifacts.exe en build_manifest.json")
    exe_sha_bm = str(exe_info.get("sha256", ""))
    exe_bytes_bm = exe_info.get("bytes")
    if (
        not _SHA256_RE.fullmatch(exe_sha_bm)
        or not isinstance(exe_bytes_bm, int)
        or isinstance(exe_bytes_bm, bool)
        or exe_bytes_bm <= 0
    ):
        raise EmpaquetadoCopyleftError("Metadatos de EXE inválidos en build_manifest.json")
    if exe_sha_real != exe_sha_bm or exe_bytes_real != exe_bytes_bm:
        raise EmpaquetadoCopyleftError(
            f"EXE real en disco ({exe_sha_real[:12]}, {exe_bytes_real} B) no coincide con build_manifest ({exe_sha_bm[:12]}, {exe_bytes_bm} B)"
        )

    # Cargar y verificar hash en disco de TODOS los artefactos 03B registrados
    cargados: dict[str, dict[str, Any]] = {}
    for clave in _ARTEFACTOS_03B_OBLIGATORIOS:
        cargados[clave] = _cargar_json_03b_verificado(build_dir, artifacts.get(clave), clave=clave)

    # Cruzar EXE real contra exe_sha256.json, inventory.json, reconciliation_report.json y sbom.spdx.json
    reg_exe = cargados["exe_sha256_json"]
    if (
        reg_exe.get("archivo") != "SkyClawApp.exe"
        or reg_exe.get("sha256") != exe_sha_real
        or reg_exe.get("bytes") != exe_bytes_real
    ):
        raise EmpaquetadoCopyleftError("Discrepancia de EXE real contra exe_sha256.json")

    inv_exe = cargados["inventory_json"].get("exe")
    if (
        not isinstance(inv_exe, Mapping)
        or inv_exe.get("sha256") != exe_sha_real
        or inv_exe.get("bytes") != exe_bytes_real
    ):
        raise EmpaquetadoCopyleftError("Mezcla de EXE: inventory.json.exe no coincide con el EXE real")

    rec_exe = cargados["reconciliation_report_json"].get("exe")
    if (
        not isinstance(rec_exe, Mapping)
        or rec_exe.get("sha256") != exe_sha_real
        or rec_exe.get("bytes") != exe_bytes_real
    ):
        raise EmpaquetadoCopyleftError("Mezcla de EXE: reconciliation_report.json.exe no coincide con el EXE real")

    # Los informes anteriores podían clasificar estas DLL como bibliotecas de
    # sistema sin vetar el empaquetado. Contrastar ambas fuentes de evidencia.
    entradas = cargados["inventory_json"].get("entries")
    if (
        cargados["reconciliation_report_json"].get("windows_system_dlls") != []
        or not isinstance(entradas, list)
        or not entradas
        or any(
            not isinstance(item, Mapping)
            or not isinstance(item.get("name"), str)
            or not item["name"]
            or es_runtime_windows(item["name"])
            for item in entradas
        )
    ):
        raise EmpaquetadoCopyleftError("No se acredita la ausencia del runtime de Microsoft en el EXE")

    sbom = cargados["sbom_spdx_json"]
    if (
        sbom.get("spdxVersion") != "SPDX-2.3"
        or sbom.get("dataLicense") != "CC0-1.0"
        or sbom.get("SPDXID") != "SPDXRef-DOCUMENT"
    ):
        raise EmpaquetadoCopyleftError("SBOM no cumple cabecera mínima SPDX-2.3")
    sbom_pkgs = sbom.get("packages")
    if not isinstance(sbom_pkgs, list):
        raise EmpaquetadoCopyleftError("SBOM sin lista 'packages'")

    exe_en_sbom = [
        p for p in sbom_pkgs if isinstance(p, Mapping) and p.get("SPDXID") == "SPDXRef-Package-SkyClawApp-Exe"
    ]
    if len(exe_en_sbom) != 1:
        raise EmpaquetadoCopyleftError("SBOM no contiene exactamente un paquete SPDXRef-Package-SkyClawApp-Exe")
    checksums_exe = exe_en_sbom[0].get("checksums", [])
    if not any(
        isinstance(c, Mapping) and c.get("algorithm") == "SHA256" and c.get("checksumValue") == exe_sha_real
        for c in checksums_exe
    ):
        raise EmpaquetadoCopyleftError("SBOM SPDXRef-Package-SkyClawApp-Exe no coincide con el SHA-256 del EXE real")

    sbom_ver_por_pkg = {
        normalizar_pep503(str(p.get("name", ""))): str(p.get("versionInfo", ""))
        for p in sbom_pkgs
        if isinstance(p, Mapping) and p.get("name")
    }
    for nom, meta in sorted(COMPONENTES_COPYLEFT_REQUERIDOS.items()):
        if sbom_ver_por_pkg.get(nom) != meta["version"]:
            raise EmpaquetadoCopyleftError(
                f"SBOM no registra {nom}=={meta['version']} (actual={sbom_ver_por_pkg.get(nom)!r})"
            )

    redist = {
        normalizar_pep503(str(p))
        for p in cargados["reconciliation_report_json"].get("packages_summary", {}).get("redistributed", [])
    }
    faltantes = sorted(set(COMPONENTES_COPYLEFT_REQUERIDOS) - redist)
    if faltantes:
        raise EmpaquetadoCopyleftError(
            f"Componentes copyleft esperados ausentes en reconciliación efectiva: {faltantes}"
        )

    evidencia_env = _derivar_evidencia_build_env(cargados["build_env_json"])

    # Verificar rutas y hashes de lockfiles declarados en build_manifest (B02-12)
    lock_rt_name = _PERFIL_A_LOCK[perfil]
    lock_rt_obj = build_manifest.get("lockfiles", {}).get("runtime", {})
    lock_bd_obj = build_manifest.get("lockfiles", {}).get("build", {})
    if str(lock_rt_obj.get("path", "")) != lock_rt_name:
        raise EmpaquetadoCopyleftError(
            f"Ruta lockfiles.runtime.path inválida en build_manifest: {lock_rt_obj.get('path')!r} != {lock_rt_name!r}"
        )
    if str(lock_bd_obj.get("path", "")) != "requirements-build.lock":
        raise EmpaquetadoCopyleftError(
            f"Ruta lockfiles.build.path inválida en build_manifest: {lock_bd_obj.get('path')!r} != 'requirements-build.lock'"
        )
    lock_rt_bm = str(lock_rt_obj.get("sha256", ""))
    lock_bd_bm = str(lock_bd_obj.get("sha256", ""))
    if not _SHA256_RE.fullmatch(lock_rt_bm) or not _SHA256_RE.fullmatch(lock_bd_bm):
        raise EmpaquetadoCopyleftError("lockfiles.runtime/build sin SHA-256 válidos en build_manifest.json")

    spdx_official = build_manifest.get("spdx_official_schema_validation", {})
    return {
        "commit_sha": commit,
        "tree_sha": tree,
        "exe_sha256": exe_sha_real,
        "exe_bytes": exe_bytes_real,
        "lock_rt_name": lock_rt_name,
        "lock_rt_sha256": lock_rt_bm,
        "lock_bd_sha256": lock_bd_bm,
        "inputs_sha256": dict(pre.get("inputs_sha256", {})),
        "build_manifest_sha256": sha256_archivo(bm_path)[0],
        "artifacts_sha256": {k: str(artifacts[k]["sha256"]) for k in _ARTEFACTOS_03B_OBLIGATORIOS},
        "spdx_official_schema_validation": {
            "status": str(spdx_official.get("status", "not_executed"))
            if isinstance(spdx_official, Mapping)
            else "not_executed",
            "schema_source": str(spdx_official.get("schema_source", "")) if isinstance(spdx_official, Mapping) else "",
        },
        "build_env_evidence": evidencia_env,
        "redistributed_count": len(redist),
    }


def _verificar_sdist_pkg_info(sdist_path: Path, *, expected_name: str, expected_version: str) -> None:
    """Verifica que el sdist .tar.gz contenga PKG-INFO coherente con Name y Version esperados (B02-06)."""
    encontrado = False
    with tarfile.open(sdist_path, "r:gz") as tf:
        for member in tf:
            norm = member.name[2:] if member.name.startswith("./") else member.name
            partes = norm.split("/")
            if member.isfile() and len(partes) == 2 and partes[1] == "PKG-INFO":
                fh = tf.extractfile(member)
                if fh is None:
                    continue
                texto = fh.read(256_000).decode("utf-8", errors="replace")
                nom_pkg = ""
                ver_pkg = ""
                for ln in texto.splitlines():
                    if not ln.strip():
                        break
                    if ln.lower().startswith("name:"):
                        nom_pkg = normalizar_pep503(ln.split(":", 1)[1].strip())
                    elif ln.lower().startswith("version:"):
                        ver_pkg = ln.split(":", 1)[1].strip()
                if nom_pkg != normalizar_pep503(expected_name) or ver_pkg != expected_version:
                    raise EmpaquetadoCopyleftError(
                        f"PKG-INFO de {sdist_path.name} no coincide: "
                        f"({nom_pkg}=={ver_pkg}) != ({expected_name}=={expected_version})"
                    )
                encontrado = True
                break
    if not encontrado:
        raise EmpaquetadoCopyleftError(f"sdist {sdist_path.name} carece de PKG-INFO de nivel superior")


def _derivar_estado_revision_componente(entrada_manifest: Mapping[str, Any] | None) -> tuple[str, str]:
    """Deriva ``(legal_review_status, publication_blocker)`` desde la entrada real en ``manifest.json`` (fail-closed)."""
    if not isinstance(entrada_manifest, Mapping):
        return ("PENDING_LEGAL_REVIEW", "OPEN_UNRESOLVED_QUESTION")
    evidencia_ok = str(entrada_manifest.get("evidence_status", "")).strip() == "VERIFIED_EXACT_ARTIFACT"
    cobertura_ok = str(entrada_manifest.get("document_coverage", "")).strip() == "FULL_TEXT_VERIFIED"
    sin_preguntas = str(entrada_manifest.get("unresolved_questions", "")).strip() == ""
    tiene_resolucion = bool(str(entrada_manifest.get("owner_resolution", "")).strip())
    if evidencia_ok and cobertura_ok and sin_preguntas and tiene_resolucion:
        return ("RESOLVED_BY_OWNER", "NONE")
    return ("PENDING_LEGAL_REVIEW", "OPEN_UNRESOLVED_QUESTION")


def _resolver_version_app_desde_pyproject(
    pyproject_bytes: bytes,
    *,
    app_version: str | None = None,
) -> str:
    data = tomllib.loads(pyproject_bytes.decode("utf-8"))
    proj = data.get("project", {})
    version_estatica = (
        str(proj["version"]).strip()
        if isinstance(proj, Mapping) and isinstance(proj.get("version"), str) and proj["version"].strip()
        else None
    )
    if version_estatica is not None:
        if app_version is not None and app_version.strip() != version_estatica:
            raise EmpaquetadoCopyleftError(
                f"app_version override ({app_version!r}) discrepa de la versión real del commit ({version_estatica!r})"
            )
        return version_estatica

    if app_version is not None:
        limpia = app_version.strip()
        if not limpia or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", limpia) or ".." in limpia:
            raise EmpaquetadoCopyleftError(f"app_version inválido: {app_version!r}")
        return limpia
    return "0.3.0"


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Rechaza cualquier redirección HTTP que salga del esquema HTTPS."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        if not newurl.lower().startswith("https://"):
            raise EmpaquetadoCopyleftError(f"Redirección rechazada por no ser HTTPS: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _leer_url_https(url: str, *, timeout: int) -> bytes:
    """Descarga bytes estrictamente vía HTTPS, bloqueando esquemas no-HTTPS y redirecciones a HTTP."""
    if not url.lower().startswith("https://"):
        raise EmpaquetadoCopyleftError(f"URL rechazada por no ser HTTPS: {url}")
    opener = urllib.request.build_opener(_HttpsOnlyRedirectHandler)
    with opener.open(url, timeout=timeout) as resp:
        final_url = str(resp.geturl() or url)
        if not final_url.lower().startswith("https://"):
            raise EmpaquetadoCopyleftError(f"Redirección final rechazada por no ser HTTPS: {final_url}")
        return bytes(resp.read())


def descargar_sdists_verificados(
    *,
    lockfile_path: Path,
    out_dir: Path,
) -> dict[str, Path]:
    """Descarga los 9 sdists ``.tar.gz`` copyleft desde PyPI verificando HTTPS, SHA-256 del lockfile y ``PKG-INFO``."""
    if not lockfile_path.is_file():
        raise EmpaquetadoCopyleftError(f"Lockfile inexistente: {lockfile_path}")
    lock = parsear_lockfile_texto(lockfile_path.read_text(encoding="utf-8"))
    out_dir.mkdir(parents=True, exist_ok=True)
    descargados: dict[str, Path] = {}

    for nombre, meta in sorted(COMPONENTES_COPYLEFT_REQUERIDOS.items()):
        ver = meta["version"]
        if nombre not in lock:
            raise EmpaquetadoCopyleftError(f"Componente copyleft '{nombre}' ausente en {lockfile_path.name}")
        allowed_hashes = lock[nombre]["hashes"]
        meta_url = f"https://pypi.org/pypi/{nombre}/{ver}/json"
        try:
            payload = json.loads(_leer_url_https(meta_url, timeout=30).decode("utf-8"))
        except EmpaquetadoCopyleftError:
            raise
        except Exception as exc:
            raise EmpaquetadoCopyleftError(f"No se pudo consultar metadata PyPI de {nombre}=={ver}: {exc}") from exc

        urls = payload.get("urls") if isinstance(payload, Mapping) else None
        if not isinstance(urls, list):
            raise EmpaquetadoCopyleftError(f"Metadata PyPI inválida para {nombre}=={ver}")

        candidato = next(
            (
                u
                for u in urls
                if isinstance(u, Mapping)
                and u.get("packagetype") == "sdist"
                and str(u.get("filename", "")).endswith(".tar.gz")
                and isinstance(u.get("digests"), Mapping)
                and str(u["digests"].get("sha256", "")).lower() in allowed_hashes
            ),
            None,
        )
        if candidato is None:
            raise EmpaquetadoCopyleftError(
                f"Ningún sdist .tar.gz en PyPI coincide con los hashes autorizados de {nombre}=={ver}"
            )
        dl_url = str(candidato.get("url", "")).strip()
        if not dl_url.lower().startswith("https://"):
            raise EmpaquetadoCopyleftError(f"URL de descarga rechazada por no ser HTTPS para {nombre}=={ver}: {dl_url}")

        try:
            raw = _leer_url_https(dl_url, timeout=60)
        except EmpaquetadoCopyleftError:
            raise
        except Exception as exc:
            raise EmpaquetadoCopyleftError(f"Fallo descargando sdist {nombre}=={ver}: {exc}") from exc

        sha_real = hashlib.sha256(raw).hexdigest()
        if sha_real not in allowed_hashes:
            raise EmpaquetadoCopyleftError(
                f"Hash SHA-256 descargado de {nombre}=={ver} ({sha_real[:12]}) no coincide con {lockfile_path.name}"
            )

        dest = out_dir / f"{nombre}-{ver}.tar.gz"
        tmp_dest = out_dir / f".tmp-{nombre}-{ver}.tar.gz"
        try:
            tmp_dest.write_bytes(raw)
            err_tar = validar_archivo_comprimido_seguro(tmp_dest)
            if err_tar:
                raise EmpaquetadoCopyleftError(f"sdist descargado inseguro ({dest.name}): {err_tar}")
            _verificar_sdist_pkg_info(tmp_dest, expected_name=nombre, expected_version=ver)
            tmp_dest.replace(dest)
        except Exception:
            tmp_dest.unlink(missing_ok=True)
            raise
        descargados[nombre] = dest

    return descargados


def _verificar_git_commit_y_tree(repo_root: Path, *, commit_sha: str, tree_sha: str) -> None:
    """Comprueba en Git que commit_sha existe y apunta exactamente a tree_sha (una sola identidad fuente)."""
    env = entorno_git_fuentes()
    proc_c = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--verify", f"{commit_sha}^{{commit}}"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc_c.returncode != 0 or proc_c.stdout.strip() != commit_sha:
        raise EmpaquetadoCopyleftError(f"Commit {commit_sha} no existe en el repositorio {repo_root}")
    proc_t = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--verify", f"{commit_sha}^{{tree}}"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc_t.returncode != 0 or proc_t.stdout.strip() != tree_sha:
        raise EmpaquetadoCopyleftError(
            f"Tree real de Git ({proc_t.stdout.strip()}) no coincide con build_manifest.git.tree ({tree_sha})"
        )


def _archivar_fuentes_git(repo_root: Path, commit_sha: str, app_zip_path: Path) -> None:
    """Escribe en el área de preparación el ZIP del mismo repositorio que se verificó."""
    proc_git = subprocess.run(
        [
            "git",
            "-C",
            str(repo_root),
            "-c",
            "core.autocrlf=false",
            "archive",
            "--format=zip",
            "-o",
            str(app_zip_path),
            commit_sha,
            "--",
            *RUTAS_FUENTE,
        ],
        env=entorno_git_fuentes(),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if proc_git.returncode != 0 or not app_zip_path.is_file():
        raise EmpaquetadoCopyleftError(f"git archive falló para {commit_sha}: {proc_git.stderr.strip()}")


def empaquetar_paquete_cumplimiento(
    *,
    perfil: str,
    build_dir: Path,
    exe_path: Path,
    sources_dir: Path,
    out_dir: Path,
    repo_root: Path,
    app_version: str | None = None,
) -> dict[str, Any]:
    """Construye y verifica ``SkyClawApp-<version>-<profile>-compliance-sources.zip`` desde una sola identidad fuente."""
    out_res = validar_ruta_destino_exclusiva(out_dir, repo_root, etiqueta="out_dir")
    if not sources_dir.is_dir():
        raise EmpaquetadoCopyleftError(f"Directorio de fuentes no existe: {sources_dir}")
    verificar_sin_reparse_en_cadena(sources_dir, etiqueta="sources_dir")

    # 1. Validar EXE real y los 6 artefactos 03B schema 2
    identidad = validar_identidad_build(
        build_dir=build_dir,
        exe_path=exe_path,
        perfil=perfil,
        repo_root=repo_root,
    )
    commit_sha = identidad["commit_sha"]
    tree_sha = identidad["tree_sha"]
    _verificar_git_commit_y_tree(repo_root, commit_sha=commit_sha, tree_sha=tree_sha)

    # 2. Staging exclusivo
    staging_parent = Path(tempfile.mkdtemp(prefix="skyclaw-copyleft-pack-"))
    staging = staging_parent / "bundle_tree"
    staging.mkdir()
    try:
        # 2a. Snapshot inmutable único del commit vía git archive (nunca mezcla working tree)
        app_rel = f"app_source/sky_claw_{commit_sha[:12]}.zip"
        app_zip_path = staging / app_rel
        app_zip_path.parent.mkdir(parents=True, exist_ok=True)
        _archivar_fuentes_git(repo_root, commit_sha, app_zip_path)
        err_app_zip = validar_archivo_comprimido_seguro(app_zip_path)
        if err_app_zip:
            raise EmpaquetadoCopyleftError(f"app_source ZIP inseguro: {err_app_zip}")
        app_sha, _ = sha256_archivo(app_zip_path)

        # 2b. Extraer TODOS los materiales del repo EXCLUSIVAMENTE desde app_source (una sola identidad fuente)
        with zipfile.ZipFile(app_zip_path, "r") as azf:
            try:
                verificar_archivo_fuentes(azf, commit_sha)
            except ValueError as exc:
                raise EmpaquetadoCopyleftError(str(exc)) from exc
            app_members = {i.filename for i in azf.infolist() if not i.is_dir()}
            requeridos_en_snapshot = (
                "pyproject.toml",
                "sky_claw.spec",
                "requirements.lock",
                "requirements-native-parallax.lock",
                "requirements-build.lock",
                "docs/compliance/REBUILD_WITH_MODIFIED_LGPL.md",
                "scripts/recombinar_lgpl.py",
                "THIRD_PARTY_NOTICES.md",
                "licenses/third_party/manifest.json",
            )
            for req in requeridos_en_snapshot:
                if req not in app_members:
                    raise EmpaquetadoCopyleftError(f"El commit {commit_sha[:12]} carece de archivo requerido: {req}")

            # Verificar que los locks del commit coinciden exactamente con build_manifest.lockfiles
            lock_rt_bytes = azf.read(identidad["lock_rt_name"])
            lock_bd_bytes = azf.read("requirements-build.lock")
            if hashlib.sha256(lock_rt_bytes).hexdigest() != identidad["lock_rt_sha256"]:
                raise EmpaquetadoCopyleftError(
                    f"Drift de {identidad['lock_rt_name']}: snapshot {commit_sha[:12]} != build_manifest"
                )
            if hashlib.sha256(lock_bd_bytes).hexdigest() != identidad["lock_bd_sha256"]:
                raise EmpaquetadoCopyleftError(
                    f"Drift de requirements-build.lock: snapshot {commit_sha[:12]} != build_manifest"
                )

            # Censo AT-07 sobre manifest.json y ambos locks DEL MISMO SNAPSHOT
            pr_lic_01_bytes = azf.read("licenses/third_party/manifest.json")
            pr_lic_01_manifest = cargar_json_estricto(pr_lic_01_bytes)
            lock_base_text = azf.read("requirements.lock").decode("utf-8")
            lock_np_text = azf.read("requirements-native-parallax.lock").decode("utf-8")
            censo = censar_componentes_copyleft(
                pr_lic_01_manifest,
                lock_base_text,
                lock_np_text,
                locks_como_texto=True,
            )
            if censo["errores"]:
                raise EmpaquetadoCopyleftError("Censo copyleft falló: " + "; ".join(censo["errores"]))

            lock_rt = parsear_lockfile_texto(lock_rt_bytes.decode("utf-8"))
            version_app = _resolver_version_app_desde_pyproject(azf.read("pyproject.toml"), app_version=app_version)

            # Copiar guía, script standalone y textos legales PR-LIC-01 desde el mismo snapshot inmutable
            (staging / "REBUILD_WITH_MODIFIED_LGPL.md").write_bytes(
                azf.read("docs/compliance/REBUILD_WITH_MODIFIED_LGPL.md")
            )
            (staging / "recombinar_lgpl.py").write_bytes(azf.read("scripts/recombinar_lgpl.py"))
            lic_dst = staging / "licenses"
            lic_dst.mkdir(parents=True, exist_ok=True)
            (lic_dst / "THIRD_PARTY_NOTICES.md").write_bytes(azf.read("THIRD_PARTY_NOTICES.md"))
            (lic_dst / "pr_lic_01_manifest.json").write_bytes(pr_lic_01_bytes)
            for member in sorted(app_members):
                if member.startswith("licenses/third_party/texts/"):
                    rel_t = member.removeprefix("licenses/third_party/")
                    dest_t = lic_dst / rel_t
                    dest_t.parent.mkdir(parents=True, exist_ok=True)
                    dest_t.write_bytes(azf.read(member))

        # 2c. Copiar y verificar los 9 sdists contra hashes del lock y PKG-INFO interno
        comp_entries: list[dict[str, Any]] = []
        build_env_ev = identidad["build_env_evidence"]
        manifest_por_nombre: dict[str, Mapping[str, Any]] = {
            _normalizar_pep503(str(c.get("name", ""))): c
            for c in pr_lic_01_manifest.get("components", [])
            if isinstance(c, Mapping) and str(c.get("type", "")).strip() == "pypi_package"
        }
        for nombre, meta in sorted(COMPONENTES_COPYLEFT_REQUERIDOS.items()):
            ver = meta["version"]
            sdist_fn = f"{nombre}-{ver}.tar.gz"
            src_cand = sources_dir / sdist_fn
            if not src_cand.is_file():
                raise EmpaquetadoCopyleftError(f"Falta sdist verificado en sources_dir: {src_cand}")
            verificar_sin_reparse_en_cadena(src_cand, etiqueta=sdist_fn)
            err_tar = validar_archivo_comprimido_seguro(src_cand)
            if err_tar:
                raise EmpaquetadoCopyleftError(f"sdist inseguro ({sdist_fn}): {err_tar}")
            _verificar_sdist_pkg_info(src_cand, expected_name=nombre, expected_version=ver)

            sdist_sha, sdist_bytes = sha256_archivo(src_cand)
            if sdist_sha not in lock_rt[nombre]["hashes"]:
                raise EmpaquetadoCopyleftError(
                    f"Hash de {sdist_fn} ({sdist_sha[:12]}) no figura entre los hashes autorizados en {_PERFIL_A_LOCK[perfil]}"
                )
            sub = "lgpl" if meta["grupo"] == "LGPL-2.1-or-later" else "mpl"
            rel_dst = f"sources/{sub}/{sdist_fn}"
            dst_p = staging / rel_dst
            dst_p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_cand, dst_p)

            ev_pkg = build_env_ev[nombre]
            legal_review_status, publication_blocker = _derivar_estado_revision_componente(
                manifest_por_nombre.get(_normalizar_pep503(nombre))
            )
            comp_entries.append(
                {
                    "component_id": f"pypi:{nombre}@{ver}",
                    "name": nombre,
                    "version": ver,
                    "group": meta["grupo"],
                    "license_concluded": meta["licencia_concluida"],
                    "distribution_abi": ev_pkg["distribution_abi"],
                    "build_env_record_files_count": ev_pkg["record_files_count"],
                    "build_env_wheel_metadata_sha256": ev_pkg["wheel_metadata_sha256"],
                    "wheel_attribution_source": "derived_from_build_env_record_and_lock_hashes",
                    "sdist_filename": sdist_fn,
                    "sdist_sha256": sdist_sha,
                    "sdist_bytes": sdist_bytes,
                    "bundle_source_path": rel_dst,
                    "upstream_source_ref": f"https://pypi.org/project/{nombre}/{ver}/",
                    "covered_files": meta["archivos_cubiertos"],
                    "correspondence_evidence": meta["correspondencia"],
                    "vendored_notices_ref": meta["avisos_vendorizados"],
                    "relink_required": meta["relink_requerido"],
                    "local_modifications": False,
                    "legal_review_status": legal_review_status,
                    "publication_blocker": publication_blocker,
                }
            )

        # 2d. Escribir compliance_manifest.json
        manifest: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "created_utc": datetime.now(UTC).isoformat(),
            "commit_sha": commit_sha,
            "tree_sha": tree_sha,
            "app_version": version_app,
            "profile": perfil,
            "exe_name": "SkyClawApp.exe",
            "exe_sha256": identidad["exe_sha256"],
            "exe_bytes": identidad["exe_bytes"],
            "technical_bundle_valid": True,
            "legal_certification": False,
            "public_distribution_satisfied": False,
            "spdx_official_schema_validation": identidad["spdx_official_schema_validation"],
            "evidence_03b_sha256": {
                "build_manifest_json": identidad["build_manifest_sha256"],
                **identidad["artifacts_sha256"],
            },
            "lockfiles_sha256": {
                "runtime": identidad["lock_rt_sha256"],
                "build": identidad["lock_bd_sha256"],
            },
            "hash_normalization": {
                "bundle_binary_files": "raw_bytes_sha256",
                "pr_lic_01_text_documents": "lf_canonical_sha256",
            },
            "app_source_archive": app_rel,
            "app_source_sha256": app_sha,
            "components": comp_entries,
            "retained_legal_blockers": list(RETAINED_LEGAL_BLOCKERS),
        }
        (staging / "compliance_manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )

        # 2e. Generar SHA256SUMS.txt no circular en modo binario
        sum_lines: list[str] = []
        for f in sorted(staging.rglob("*")):
            if f.is_file():
                rel = f.relative_to(staging).as_posix()
                sum_lines.append(f"{sha256_archivo(f)[0]}  {rel}")
        (staging / "SHA256SUMS.txt").write_bytes(("\n".join(sum_lines) + "\n").encode("utf-8"))

        # 2f. Empaquetar ZIP en staging y verificar antes de promover
        zip_name = f"SkyClawApp-{version_app}-{perfil}-compliance-sources.zip"
        tmp_zip = staging_parent / zip_name
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for f in sorted(staging.rglob("*")):
                if f.is_file():
                    zf.write(f, f.relative_to(staging).as_posix())

        verif = verificar_paquete_cumplimiento(
            tmp_zip,
            expected_commit=commit_sha,
            expected_profile=perfil,
            expected_exe_sha256=identidad["exe_sha256"],
        )
        if not verif["technical_bundle_valid"]:
            raise EmpaquetadoCopyleftError(f"Auto-verificación del paquete falló: {verif['errors']}")

        # 2g. Promoción atómica a salida exclusiva y re-verificación de hash final
        out_res.mkdir(parents=True, exist_ok=False)
        final_zip = out_res / zip_name
        shutil.copy2(tmp_zip, final_zip)
        final_sha, final_bytes = sha256_archivo(final_zip)
        if final_sha != verif["zip_sha256"] or final_bytes != verif["zip_bytes"]:
            raise EmpaquetadoCopyleftError("El ZIP promovido difiere del ZIP verificado en staging")

        resumen = {
            "schema_version": SCHEMA_VERSION,
            "bundle_zip": final_zip.name,
            "bundle_zip_sha256": final_sha,
            "bundle_zip_bytes": final_bytes,
            "commit_sha": commit_sha,
            "tree_sha": tree_sha,
            "profile": perfil,
            "exe_sha256": identidad["exe_sha256"],
            "technical_bundle_valid": True,
            "legal_certification": False,
            "public_distribution_satisfied": False,
            "spdx_official_schema_validation": identidad["spdx_official_schema_validation"],
            "verification": {k: v for k, v in verif.items() if k != "manifest"},
        }
        (out_res / "bundle_verification_report.json").write_text(
            json.dumps(resumen, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        return resumen
    finally:
        shutil.rmtree(staging_parent, ignore_errors=True)


def _construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Empaqueta y verifica el paquete acompañante de fuentes copyleft (PR-LIC-02)."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pack = sub.add_parser("pack", help="Genera y verifica SkyClawApp-*-compliance-sources.zip.")
    p_pack.add_argument("--profile", choices=tuple(_PERFIL_A_LOCK), required=True)
    p_pack.add_argument(
        "--build-dir", type=Path, required=True, help="Directorio de evidencias 03B (build_manifest.json, etc.)."
    )
    p_pack.add_argument("--exe", type=Path, required=True, help="Ruta al SkyClawApp.exe real del build 03B (B02-06).")
    p_pack.add_argument(
        "--sources-dir", type=Path, required=True, help="Directorio con los 9 sdists .tar.gz verificados."
    )
    p_pack.add_argument(
        "--out-dir", type=Path, required=True, help="Directorio destino nuevo y exclusivo fuera del repo."
    )
    p_pack.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)
    p_pack.add_argument("--app-version", type=str, default=None)

    p_fetch = sub.add_parser(
        "fetch-sources",
        help="Descarga los 9 sdists .tar.gz copyleft desde PyPI verificando HTTPS, SHA-256 del lockfile y PKG-INFO.",
    )
    p_fetch.add_argument("--profile", choices=tuple(_PERFIL_A_LOCK), default="base")
    p_fetch.add_argument(
        "--out-dir", type=Path, required=True, help="Directorio destino para los 9 sdists verificados."
    )
    p_fetch.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)

    p_ver = sub.add_parser("verify", help="Verifica un paquete acompañante existente.")
    p_ver.add_argument("bundle_zip", type=Path)
    p_ver.add_argument("--expected-bundle-sha256", type=str, default=None)
    p_ver.add_argument("--expected-commit", type=str, default=None)
    p_ver.add_argument("--expected-profile", choices=tuple(_PERFIL_A_LOCK), default=None)
    p_ver.add_argument("--expected-exe-sha256", type=str, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _construir_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.cmd == "pack":
            res = empaquetar_paquete_cumplimiento(
                perfil=args.profile,
                build_dir=args.build_dir,
                exe_path=args.exe,
                sources_dir=args.sources_dir,
                out_dir=args.out_dir,
                repo_root=args.repo_root,
                app_version=args.app_version,
            )
            print(json.dumps(res, indent=2, sort_keys=True))
            return 0

        if args.cmd == "fetch-sources":
            lock_path = args.repo_root / _PERFIL_A_LOCK[args.profile]
            desc = descargar_sdists_verificados(lockfile_path=lock_path, out_dir=args.out_dir)
            print(
                json.dumps(
                    {"profile": args.profile, "count": len(desc), "files": sorted(p.name for p in desc.values())},
                    indent=2,
                    sort_keys=True,
                )
            )
            return 0

        res = verificar_paquete_cumplimiento(
            args.bundle_zip,
            expected_bundle_sha256=args.expected_bundle_sha256,
            expected_commit=args.expected_commit,
            expected_profile=args.expected_profile,
            expected_exe_sha256=args.expected_exe_sha256,
        )
        res_out = {k: v for k, v in res.items() if k != "manifest"}
        print(json.dumps(res_out, indent=2, sort_keys=True))
        return 0 if res["technical_bundle_valid"] else 1
    except (EmpaquetadoCopyleftError, RecombinacionError) as exc:
        print(f"ERROR FAIL-CLOSED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
