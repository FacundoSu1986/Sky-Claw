"""Recombinador standalone de bibliotecas LGPL para SkyClawApp.exe onefile (PR-LIC-02).

Este script vive tanto en ``scripts/recombinar_lgpl.py`` como en la raíz del paquete
acompañante ``SkyClawApp-<version>-<profile>-compliance-sources.zip`` y constituye el
**contrato único de validación** (compartido por ``empaquetar_fuentes_copyleft.py`` y
por el receptor limpio).

Reglas de diseño:
- 100 % biblioteca estándar de Python (cero imports de ``sky_claw`` o ``scripts``).
- Valida íntegramente el paquete acompañante (ZIP externo, ``SHA256SUMS.txt`` no vacío
  ni duplicado, ``compliance_manifest.json`` estricto sin claves duplicadas, documentos
  obligatorios, ``app_source`` y los 9 ``sdist`` anidados) **antes** de extraer código o
  lanzar subprocesos.
- Distingue integridad interna (checksums dentro del paquete) de autenticidad externa
  (``--expected-bundle-sha256``): los checksums internos no autentican un paquete hostil.
- Copia paquete y ruedas a un snapshot privado antes de validar e instalar (mitiga TOCTOU).
- Soporta sustitución de 1..N ruedas LGPL modificadas con cobertura 100 % de ``RECORD``,
  verificación de versión contra el manifiesto, detección de colisiones multi-wheel y
  verificación post-instalación + post-promoción del EXE.
- No promete sandbox frente a un adversario con control total del host ni certifica
  cumplimiento legal (``legal_certification = False``).
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import csv
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

PAQUETES_LGPL_AUTORIZADOS: frozenset[str] = frozenset({"py7zr", "multivolumefile", "pybcj", "inflate64", "pyppmd"})

# Catálogo canónico de los 9 componentes copyleft requeridos en el paquete acompañante
COMPONENTES_COPYLEFT_BASE: dict[str, dict[str, Any]] = {
    "py7zr": {
        "version": "1.1.3",
        "grupo": "LGPL-2.1-or-later",
        "licencia_concluida": "LGPL-2.1-or-later",
        "es_pure_python": True,
        "relink_requerido": True,
    },
    "multivolumefile": {
        "version": "0.2.3",
        "grupo": "LGPL-2.1-or-later",
        "licencia_concluida": "LGPL-2.1-or-later",
        "es_pure_python": True,
        "relink_requerido": True,
    },
    "pybcj": {
        "version": "1.0.7",
        "grupo": "LGPL-2.1-or-later",
        "licencia_concluida": "LGPL-2.1-or-later",
        "es_pure_python": False,
        "relink_requerido": True,
    },
    "inflate64": {
        "version": "1.0.4",
        "grupo": "LGPL-2.1-or-later",
        "licencia_concluida": "LGPL-2.1-or-later",
        "es_pure_python": False,
        "relink_requerido": True,
    },
    "pyppmd": {
        "version": "1.3.1",
        "grupo": "LGPL-2.1-or-later",
        "licencia_concluida": "LGPL-2.1-or-later",
        "es_pure_python": False,
        "relink_requerido": True,
    },
    "bidict": {
        "version": "0.23.1",
        "grupo": "MPL-2.0",
        "licencia_concluida": "MPL-2.0",
        "es_pure_python": True,
        "relink_requerido": False,
    },
    "certifi": {
        "version": "2026.10.19",
        "grupo": "MPL-2.0",
        "licencia_concluida": "MPL-2.0",
        "es_pure_python": True,
        "relink_requerido": False,
    },
    "grpcio": {
        "version": "1.80.0",
        "grupo": "MPL-2.0",
        "licencia_concluida": "Apache-2.0 AND BSD-3-Clause AND MPL-2.0",
        "es_pure_python": False,
        "relink_requerido": False,
    },
    "meteorjson": {
        "version": "3.13.0",
        "grupo": "MPL-2.0",
        "licencia_concluida": "MPL-2.0 AND (Apache-2.0 OR MIT)",
        "es_pure_python": False,
        "relink_requerido": False,
    },
}

DOCUMENTOS_OBLIGATORIOS_PAQUETE: tuple[str, ...] = (
    "compliance_manifest.json",
    "REBUILD_WITH_MODIFIED_LGPL.md",
    "recombinar_lgpl.py",
    "licenses/THIRD_PARTY_NOTICES.md",
    "licenses/pr_lic_01_manifest.json",
)

_WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_LOCK_PKG_RE = re.compile(r"^([A-Za-z0-9._-]+)==([A-Za-z0-9._+-]+)")
_LOCK_HASH_RE = re.compile(r"--hash=sha256:([0-9a-f]{64})")
_MUTABLE_REF_RE = re.compile(r"/(tree|blob)/(main|master|HEAD)(/|$)", re.IGNORECASE)
_PERFIL_A_LOCK = {
    "base": "requirements.lock",
    "native-parallax": "requirements-native-parallax.lock",
}
_APP_SOURCE_ARCHIVOS_OBLIGATORIOS: tuple[str, ...] = (
    "sky_claw.spec",
    "pyproject.toml",
    "requirements.lock",
    "requirements-native-parallax.lock",
    "requirements-build.lock",
    "THIRD_PARTY_NOTICES.md",
    "licenses/third_party/manifest.json",
    "docs/compliance/REBUILD_WITH_MODIFIED_LGPL.md",
    "scripts/recombinar_lgpl.py",
)
_EQUIVALENCIAS_SNAPSHOT: tuple[tuple[str, str], ...] = (
    ("REBUILD_WITH_MODIFIED_LGPL.md", "docs/compliance/REBUILD_WITH_MODIFIED_LGPL.md"),
    ("recombinar_lgpl.py", "scripts/recombinar_lgpl.py"),
    ("licenses/THIRD_PARTY_NOTICES.md", "THIRD_PARTY_NOTICES.md"),
    ("licenses/pr_lic_01_manifest.json", "licenses/third_party/manifest.json"),
)

MAX_ARCHIVE_ENTRIES = 60_000
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 1_500_000_000
MAX_SINGLE_MEMBER_BYTES = 300_000_000
MAX_COMPRESSION_RATIO = 100.0
MAX_MEMBER_DEPTH = 24
MAX_JSON_BYTES = 20_000_000


class RecombinacionError(ValueError):
    """Error fail-closed del contrato de validación o recombinación LGPL."""


def normalizar_pep503(nombre: str) -> str:
    return re.sub(r"[-_.]+", "-", nombre.strip()).lower()


def parsear_lockfile_texto(texto: str) -> dict[str, dict[str, Any]]:
    """Parsea un requirements*.lock (texto) con pines exactos y hashes SHA-256 (contrato compartido B02-12)."""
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


def verificar_sdist_pkg_info_en_tar(ruta_tar: Path, *, expected_name: str, expected_version: str) -> str | None:
    """Comprueba que un sdist .tar.gz contenga PKG-INFO de nivel superior coincidente con Name y Version."""
    try:
        with tarfile.open(ruta_tar, "r:gz") as tf:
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
                        return f"sdist_pkg_info_mismatch:{expected_name}:got={nom_pkg}=={ver_pkg}"
                    return None
    except (tarfile.TarError, OSError, EOFError) as exc:
        return f"sdist_pkg_info_read_error:{expected_name}:{exc}"
    return f"sdist_pkg_info_mismatch:{expected_name}:missing_PKG-INFO"


def sha256_archivo(ruta: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    with ruta.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest(), total


def es_int_estricto(valor: Any) -> bool:
    return isinstance(valor, int) and not isinstance(valor, bool)


def cargar_json_estricto(datos: bytes) -> Any:
    """Parsea JSON UTF-8 rechazando claves duplicadas, NaN/Infinity y tamaños excesivos."""
    if len(datos) > MAX_JSON_BYTES:
        raise RecombinacionError(f"JSON excede tamaño máximo permitido ({len(datos)} bytes)")

    def _sin_duplicados(pares: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pares:
            if k in out:
                raise RecombinacionError(f"Clave JSON duplicada: {k!r}")
            out[k] = v
        return out

    def _sin_constantes_invalidas(const: str) -> Any:
        raise RecombinacionError(f"Constante JSON no permitida: {const!r}")

    try:
        return json.loads(
            datos.decode("utf-8"),
            object_pairs_hook=_sin_duplicados,
            parse_constant=_sin_constantes_invalidas,
        )
    except RecombinacionError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RecombinacionError(f"JSON inválido: {exc}") from exc


def es_reparse_o_symlink(ruta: Path) -> bool:
    try:
        st = os.lstat(ruta)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    file_attrs = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(file_attrs & reparse_flag)


def verificar_sin_reparse_en_cadena(ruta: Path, *, etiqueta: str) -> None:
    actual = ruta
    for candidato in (actual, *actual.parents):
        if candidato.exists() and es_reparse_o_symlink(candidato):
            raise RecombinacionError(f"Enlace simbólico o reparse point prohibido en {etiqueta}: {candidato}")


def validar_nombre_miembro_seguro(nombre: str, *, max_depth: int = MAX_MEMBER_DEPTH) -> str | None:
    """Valida una ruta interna de ZIP/TAR/manifiesto contra traversal y alias peligrosos Windows."""
    if not nombre or "\x00" in nombre or "\\" in nombre:
        return f"unsafe_path:{nombre!r}"
    if nombre.startswith("/") or re.match(r"^[A-Za-z]:", nombre):
        return f"absolute_or_drive_path:{nombre!r}"
    partes = [p for p in nombre.split("/") if p != ""]
    if not partes or len(partes) > max_depth:
        return f"invalid_depth:{nombre!r}"
    for seg in partes:
        if seg in (".", ".."):
            return f"path_traversal:{nombre!r}"
        if ":" in seg or seg.endswith((" ", ".")) or any(ord(c) < 32 for c in seg):
            return f"unsafe_windows_segment:{nombre!r}"
        base = seg.split(".", 1)[0].upper()
        if base in _WINDOWS_RESERVED:
            return f"windows_reserved_name:{nombre!r}"
    return None


def _registrar_conflicto_archivo_directorio(
    archivos_cf: set[str], dirs_cf: set[str], nombre: str, *, es_dir: bool
) -> str | None:
    """Detecta conflictos archivo/directorio en cualquier orden (casefold Windows)."""
    norm = nombre.rstrip("/")
    partes = [p.casefold() for p in norm.split("/") if p]
    if not partes:
        return None
    ruta_cf = "/".join(partes)
    # Todos los prefijos padre son directorios implícitos
    for i in range(1, len(partes)):
        prefijo = "/".join(partes[:i])
        if prefijo in archivos_cf:
            return f"file_dir_conflict:{nombre}"
        dirs_cf.add(prefijo)
    if es_dir:
        if ruta_cf in archivos_cf:
            return f"file_dir_conflict:{nombre}"
        dirs_cf.add(ruta_cf)
    else:
        if ruta_cf in dirs_cf:
            return f"file_dir_conflict:{nombre}"
        archivos_cf.add(ruta_cf)
    return None


def validar_archivo_comprimido_seguro(
    ruta: Path,
    *,
    max_entries: int = MAX_ARCHIVE_ENTRIES,
    max_total_bytes: int = MAX_ARCHIVE_UNCOMPRESSED_BYTES,
    max_member_bytes: int = MAX_SINGLE_MEMBER_BYTES,
    max_ratio: float = MAX_COMPRESSION_RATIO,
) -> list[str]:
    """Valida seguridad de un archivo ZIP o TAR.GZ de forma acotada e incremental (B02-07)."""
    errores: list[str] = []
    nombre_l = ruta.name.lower()
    vistos_exactos: set[str] = set()
    vistos_cf: set[str] = set()
    archivos_cf: set[str] = set()
    dirs_cf: set[str] = set()
    total_bytes = 0
    conteo = 0

    if nombre_l.endswith((".zip", ".whl")):
        try:
            with zipfile.ZipFile(ruta, "r") as zf:
                for info in zf.infolist():
                    conteo += 1
                    if conteo > max_entries:
                        errores.append(f"max_entries_exceeded:{conteo}")
                        break
                    fn = info.filename
                    err_n = validar_nombre_miembro_seguro(fn)
                    if err_n:
                        errores.append(err_n)
                        continue
                    mode = info.external_attr >> 16
                    if stat.S_ISLNK(mode):
                        errores.append(f"unsafe_symlink:{fn}")
                    norm_fn = fn.rstrip("/")
                    if norm_fn in vistos_exactos:
                        errores.append(f"duplicate_member:{fn}")
                    elif norm_fn.casefold() in vistos_cf:
                        errores.append(f"case_collision:{fn}")
                    vistos_exactos.add(norm_fn)
                    vistos_cf.add(norm_fn.casefold())

                    conf = _registrar_conflicto_archivo_directorio(archivos_cf, dirs_cf, fn, es_dir=info.is_dir())
                    if conf:
                        errores.append(conf)

                    if info.file_size < 0 or info.file_size > max_member_bytes:
                        errores.append(f"member_size_exceeded:{fn}")
                    total_bytes += max(info.file_size, 0)
                    if total_bytes > max_total_bytes:
                        errores.append(f"total_size_exceeded:{total_bytes}")
                        break
                    if info.compress_size > 0 and info.file_size >= 1_048_576:
                        ratio = info.file_size / info.compress_size
                        if ratio > max_ratio:
                            errores.append(f"zip_bomb_ratio:{fn}:{ratio:.1f}")
        except (zipfile.BadZipFile, OSError) as exc:
            errores.append(f"corrupt_zip:{exc}")
        return errores

    if nombre_l.endswith((".tar.gz", ".tgz")):
        try:
            with tarfile.open(ruta, "r:gz") as tf:
                # Iteración incremental para evitar cargar metadatos sin límite con getmembers()
                for member in tf:
                    conteo += 1
                    if conteo > max_entries:
                        errores.append(f"max_entries_exceeded:{conteo}")
                        break
                    fn = member.name
                    if fn in (".", "./"):
                        continue
                    fn_limpio = fn[2:] if fn.startswith("./") else fn
                    err_n = validar_nombre_miembro_seguro(fn_limpio)
                    if err_n:
                        errores.append(err_n)
                        continue
                    if member.issym() or member.islnk():
                        errores.append(f"unsafe_link:{fn_limpio}")
                    elif not (member.isfile() or member.isdir()):
                        errores.append(f"unsafe_special_file:{fn_limpio}")
                    norm_fn = fn_limpio.rstrip("/")
                    if norm_fn in vistos_exactos:
                        errores.append(f"duplicate_member:{fn_limpio}")
                    elif norm_fn.casefold() in vistos_cf:
                        errores.append(f"case_collision:{fn_limpio}")
                    vistos_exactos.add(norm_fn)
                    vistos_cf.add(norm_fn.casefold())

                    conf = _registrar_conflicto_archivo_directorio(
                        archivos_cf, dirs_cf, fn_limpio, es_dir=member.isdir()
                    )
                    if conf:
                        errores.append(conf)

                    if member.size < 0 or member.size > max_member_bytes:
                        errores.append(f"member_size_exceeded:{fn_limpio}")
                    total_bytes += max(member.size, 0)
                    if total_bytes > max_total_bytes:
                        errores.append(f"total_size_exceeded:{total_bytes}")
                        break
                comp_bytes = ruta.stat().st_size
                if comp_bytes > 0 and total_bytes >= 1_048_576 and (total_bytes / comp_bytes) > max_ratio:
                    errores.append(f"tar_bomb_ratio:{total_bytes / comp_bytes:.1f}")
        except (tarfile.TarError, OSError, EOFError) as exc:
            errores.append(f"corrupt_tar:{exc}")
        return errores

    errores.append(f"unsupported_archive_format:{ruta.name}")
    return errores


def _validar_tar_en_memoria(datos: bytes, *, etiqueta: str, expected_name: str, expected_version: str) -> list[str]:
    """Valida seguridad y PKG-INFO de un sdist .tar.gz incrustado en el paquete sin extraerlo al disco del usuario."""
    with tempfile.TemporaryDirectory(prefix="skyclaw-tar-check-") as td:
        tmp_tar = Path(td) / Path(etiqueta).name
        tmp_tar.write_bytes(datos)
        errs = validar_archivo_comprimido_seguro(tmp_tar)
        if not errs:
            err_pkg = verificar_sdist_pkg_info_en_tar(
                tmp_tar, expected_name=expected_name, expected_version=expected_version
            )
            if err_pkg:
                errs.append(err_pkg)
        return errs


def _validar_zip_en_memoria(datos: bytes, *, etiqueta: str) -> tuple[list[str], dict[str, bytes]]:
    """Valida un ZIP anidado (app_source) sin extraerlo al disco del usuario y extrae archivos clave en memoria."""
    with tempfile.TemporaryDirectory(prefix="skyclaw-zip-check-") as td:
        tmp_zip = Path(td) / Path(etiqueta).name
        tmp_zip.write_bytes(datos)
        errs = validar_archivo_comprimido_seguro(tmp_zip)
        archivos_clave: dict[str, bytes] = {}
        if not errs:
            with zipfile.ZipFile(tmp_zip, "r") as zf:
                nombres = {i.filename for i in zf.infolist() if not i.is_dir()}
                for req in _APP_SOURCE_ARCHIVOS_OBLIGATORIOS:
                    if req in nombres:
                        archivos_clave[req] = zf.read(req)
        return errs, archivos_clave


def verificar_paquete_cumplimiento(
    bundle_zip: Path,
    *,
    expected_bundle_sha256: str | None = None,
    expected_commit: str | None = None,
    expected_profile: str | None = None,
    expected_exe_sha256: str | None = None,
) -> dict[str, Any]:
    """Contrato único de verificación para ``pack``, ``verify`` y ``recombinar_lgpl.py`` (B02-07)."""
    errores: list[str] = []
    if not bundle_zip.is_file():
        return {
            "technical_bundle_valid": False,
            "legal_certification": False,
            "public_distribution_satisfied": False,
            "errors": [f"missing_bundle_zip:{bundle_zip}"],
        }
    try:
        verificar_sin_reparse_en_cadena(bundle_zip, etiqueta="bundle_zip")
    except RecombinacionError as exc:
        return {
            "technical_bundle_valid": False,
            "legal_certification": False,
            "public_distribution_satisfied": False,
            "errors": [str(exc)],
        }

    zip_sha, zip_bytes = sha256_archivo(bundle_zip)
    if expected_bundle_sha256 and zip_sha.lower() != expected_bundle_sha256.strip().lower():
        return {
            "technical_bundle_valid": False,
            "legal_certification": False,
            "public_distribution_satisfied": False,
            "zip_sha256": zip_sha,
            "zip_bytes": zip_bytes,
            "errors": [f"bundle_sha256_mismatch:{zip_sha[:12]}!={expected_bundle_sha256[:12]}"],
        }

    err_sec = validar_archivo_comprimido_seguro(bundle_zip)
    if err_sec:
        return {
            "technical_bundle_valid": False,
            "legal_certification": False,
            "public_distribution_satisfied": False,
            "zip_sha256": zip_sha,
            "zip_bytes": zip_bytes,
            "errors": err_sec,
        }

    manifest: dict[str, Any] | None = None
    with zipfile.ZipFile(bundle_zip, "r") as zf:
        nombres = [info.filename for info in zf.infolist() if not info.is_dir()]
        set_nombres = set(nombres)

        # 1. Documentos obligatorios en la raíz/licencias
        for req_doc in DOCUMENTOS_OBLIGATORIOS_PAQUETE:
            if req_doc not in set_nombres:
                errores.append(f"missing_required_document:{req_doc}")
        if "SHA256SUMS.txt" not in set_nombres:
            errores.append("missing_sha256sums")
        if any(
            e.startswith(("missing_required_document:compliance_manifest.json", "missing_sha256sums")) for e in errores
        ):
            return {
                "technical_bundle_valid": False,
                "legal_certification": False,
                "public_distribution_satisfied": False,
                "zip_sha256": zip_sha,
                "zip_bytes": zip_bytes,
                "errors": errores,
            }

        # 2. Validación de SHA256SUMS.txt no vacío, sin duplicados, sin ciclo y cobertura 1:1
        raw_sums = zf.read("SHA256SUMS.txt").decode("utf-8", errors="strict")
        lineas_sums = [ln for ln in raw_sums.splitlines() if ln.strip()]
        if not lineas_sums:
            errores.append("empty_sha256sums")
        mapa_sums: dict[str, str] = {}
        for ln in lineas_sums:
            partes = ln.split("  ", 1)
            if len(partes) != 2 or not _SHA256_RE.fullmatch(partes[0]):
                errores.append(f"malformed_sha256sums_line:{ln[:80]}")
                continue
            h_exp, rel = partes
            err_rel = validar_nombre_miembro_seguro(rel)
            if err_rel:
                errores.append(f"unsafe_sha256sums_path:{rel}")
                continue
            if rel == "SHA256SUMS.txt":
                errores.append("circular_sha256sums_entry")
                continue
            if rel in mapa_sums:
                errores.append(f"duplicate_sha256sums_entry:{rel}")
                continue
            mapa_sums[rel] = h_exp

        esperados_en_sums = set_nombres - {"SHA256SUMS.txt"}
        for extra in sorted(esperados_en_sums - set(mapa_sums)):
            errores.append(f"unlisted_file:{extra}")
        for faltante in sorted(set(mapa_sums) - esperados_en_sums):
            errores.append(f"missing_listed_file:{faltante}")

        for rel, h_exp in sorted(mapa_sums.items()):
            if rel not in set_nombres:
                continue
            act = hashlib.sha256(zf.read(rel)).hexdigest()
            if act != h_exp:
                errores.append(f"sha256sums_mismatch:{rel}")

        # 3. Parseo estricto de compliance_manifest.json (sin claves duplicadas)
        try:
            manifest_raw = cargar_json_estricto(zf.read("compliance_manifest.json"))
        except RecombinacionError as exc:
            return {
                "technical_bundle_valid": False,
                "legal_certification": False,
                "public_distribution_satisfied": False,
                "zip_sha256": zip_sha,
                "zip_bytes": zip_bytes,
                "errors": [*errores, str(exc)],
            }

        if (
            not isinstance(manifest_raw, dict)
            or not es_int_estricto(manifest_raw.get("schema_version"))
            or manifest_raw.get("schema_version") != SCHEMA_VERSION
        ):
            errores.append("invalid_manifest_schema_version")
            return {
                "technical_bundle_valid": False,
                "legal_certification": False,
                "public_distribution_satisfied": False,
                "zip_sha256": zip_sha,
                "zip_bytes": zip_bytes,
                "errors": errores,
            }
        manifest = manifest_raw

        # 4. Campos obligatorios, tipos estrictos e identidad
        if manifest.get("technical_bundle_valid") is not True:
            errores.append("invalid_technical_bundle_valid")
        if manifest.get("legal_certification") is not False:
            errores.append("invalid_legal_certification_must_be_false")
        if manifest.get("public_distribution_satisfied") is not False:
            errores.append("invalid_public_distribution_must_be_false")
        if not es_int_estricto(manifest.get("exe_bytes")) or int(manifest["exe_bytes"]) <= 0:
            errores.append("invalid_exe_bytes")
        if not _SHA1_RE.fullmatch(str(manifest.get("commit_sha", ""))):
            errores.append("invalid_commit_sha")
        if not _SHA1_RE.fullmatch(str(manifest.get("tree_sha", ""))):
            errores.append("invalid_tree_sha")
        if not _SHA256_RE.fullmatch(str(manifest.get("exe_sha256", ""))):
            errores.append("invalid_exe_sha256")
        if manifest.get("profile") not in _PERFIL_A_LOCK:
            errores.append(f"invalid_profile:{manifest.get('profile')!r}")
        if not isinstance(manifest.get("app_version"), str) or not str(manifest.get("app_version")).strip():
            errores.append("invalid_app_version")

        if expected_commit and manifest.get("commit_sha") != expected_commit:
            errores.append(f"commit_mismatch:{manifest.get('commit_sha')}!={expected_commit}")
        if expected_profile and manifest.get("profile") != expected_profile:
            errores.append(f"profile_mismatch:{manifest.get('profile')}!={expected_profile}")
        if expected_exe_sha256 and manifest.get("exe_sha256") != expected_exe_sha256:
            errores.append(f"exe_sha_mismatch:{manifest.get('exe_sha256')}!={expected_exe_sha256}")

        # 5. Validar app_source_archive (ruta segura + hash + archivos obligatorios + locks + coherencia con materiales duplicados)
        app_rel = str(manifest.get("app_source_archive", ""))
        err_app_rel = validar_nombre_miembro_seguro(app_rel)
        app_archivos: dict[str, bytes] = {}
        lock_rt_parsed: dict[str, dict[str, Any]] | None = None
        if err_app_rel or not app_rel.startswith("app_source/"):
            errores.append(f"unsafe_manifest_ref:{app_rel}")
        elif app_rel not in set_nombres:
            errores.append(f"missing_app_source_archive:{app_rel}")
        else:
            app_bytes = zf.read(app_rel)
            app_sha_act = hashlib.sha256(app_bytes).hexdigest()
            if app_sha_act != manifest.get("app_source_sha256"):
                errores.append("app_source_sha256_mismatch")
            err_app_zip, app_archivos = _validar_zip_en_memoria(app_bytes, etiqueta=app_rel)
            if err_app_zip:
                errores.extend(f"app_source_unsafe:{e}" for e in err_app_zip)
            else:
                for req_app in _APP_SOURCE_ARCHIVOS_OBLIGATORIOS:
                    if req_app not in app_archivos:
                        errores.append(f"app_source_missing:{req_app}")
                # Coherencia entre materiales duplicados en la raíz del paquete y el snapshot inmutable app_source
                for rel_bundle, rel_app in _EQUIVALENCIAS_SNAPSHOT:
                    if (
                        rel_bundle in set_nombres
                        and rel_app in app_archivos
                        and zf.read(rel_bundle) != app_archivos[rel_app]
                    ):
                        errores.append(f"snapshot_material_mismatch:{rel_bundle}!={rel_app}")
                # Verificar huellas de locks del manifiesto contra los locks reales dentro de app_source
                perfil_m = str(manifest.get("profile", ""))
                lock_rt_name = _PERFIL_A_LOCK.get(perfil_m)
                if lock_rt_name and lock_rt_name in app_archivos:
                    lock_rt_parsed = parsear_lockfile_texto(
                        app_archivos[lock_rt_name].decode("utf-8", errors="replace")
                    )
                lockfiles_m = manifest.get("lockfiles_sha256")
                if lockfiles_m is None:
                    errores.append("missing_lockfiles_sha256")
                elif not isinstance(lockfiles_m, Mapping):
                    errores.append("invalid_lockfiles_sha256_type")
                else:
                    for clave_lock, archivo_lock in (
                        ("runtime", lock_rt_name),
                        ("build", "requirements-build.lock"),
                    ):
                        sha_m = lockfiles_m.get(clave_lock)
                        if not isinstance(sha_m, str) or not _SHA256_RE.fullmatch(sha_m):
                            errores.append(f"invalid_lockfile_{clave_lock}_sha256")
                        elif archivo_lock and archivo_lock in app_archivos:
                            sha_app = hashlib.sha256(app_archivos[archivo_lock]).hexdigest()
                            if sha_m != sha_app:
                                errores.append(f"lockfile_{clave_lock}_sha256_mismatch")

        # 6. Validar los 9 componentes copyleft (sin duplicados, exactos, versiones, ABI obligatorio, PKG-INFO y lock del perfil)
        comps = manifest.get("components")
        if not isinstance(comps, list):
            errores.append("invalid_components_list")
            comps = []

        nombres_vistos: set[str] = set()
        paths_vistos: set[str] = set()
        for comp in comps:
            if not isinstance(comp, dict):
                errores.append("invalid_component_entry")
                continue
            nom = normalizar_pep503(str(comp.get("name", "")))
            if nom in nombres_vistos:
                errores.append(f"duplicate_component:{nom}")
                continue
            nombres_vistos.add(nom)
            meta_esp = COMPONENTES_COPYLEFT_BASE.get(nom)
            if meta_esp is None:
                errores.append(f"unexpected_component:{nom}")
                continue
            if comp.get("version") != meta_esp["version"]:
                errores.append(f"version_mismatch:{nom}:{comp.get('version')}!={meta_esp['version']}")
            if comp.get("group") != meta_esp["grupo"]:
                errores.append(f"group_mismatch:{nom}:{comp.get('group')}")
            if comp.get("license_concluded") != meta_esp["licencia_concluida"]:
                errores.append(f"license_mismatch:{nom}")
            if comp.get("relink_required") is not meta_esp["relink_requerido"]:
                errores.append(f"relink_flag_mismatch:{nom}")

            url_ref = str(comp.get("upstream_source_ref", ""))
            if not url_ref.startswith("https://") or _MUTABLE_REF_RE.search(url_ref):
                errores.append(f"mutable_branch_ref:{nom}:{url_ref}")

            # Compatibilidad ABI/plataforma obligatoria (B02-12)
            whl_fn = str(comp.get("wheel_filename", ""))
            dist_abi = str(comp.get("distribution_abi", "")).strip()
            expected_abi = "py3-none-any" if meta_esp["es_pure_python"] else "cp311-win_amd64"
            if whl_fn and (
                "manylinux" in whl_fn
                or "cp312" in whl_fn
                or (not whl_fn.endswith(("py3-none-any.whl", "cp311-cp311-win_amd64.whl")))
            ):
                errores.append(f"abi_platform_mismatch:{nom}:{whl_fn}")
            if not dist_abi:
                errores.append(f"missing_distribution_abi:{nom}")
            elif dist_abi != expected_abi:
                errores.append(f"abi_platform_mismatch:{nom}:{dist_abi}!={expected_abi}")

            rel_src = str(comp.get("bundle_source_path", ""))
            err_src_rel = validar_nombre_miembro_seguro(rel_src)
            if err_src_rel or not rel_src.startswith("sources/"):
                errores.append(f"unsafe_manifest_ref:{nom}:{rel_src}")
                continue
            if rel_src.casefold() in paths_vistos:
                errores.append(f"duplicate_source_path:{rel_src}")
                continue
            paths_vistos.add(rel_src.casefold())
            if rel_src not in set_nombres:
                errores.append(f"missing_source_archive:{rel_src}")
                continue
            raw_src = zf.read(rel_src)
            sha_src = hashlib.sha256(raw_src).hexdigest()
            if sha_src != comp.get("sdist_sha256"):
                errores.append(f"source_sha256_mismatch:{nom}")
            sdist_bytes_m = comp.get("sdist_bytes")
            if sdist_bytes_m is None:
                errores.append(f"missing_sdist_bytes:{nom}")
            elif not es_int_estricto(sdist_bytes_m) or int(sdist_bytes_m) <= 0:
                errores.append(f"invalid_sdist_bytes:{nom}")
            elif int(sdist_bytes_m) != len(raw_src):
                errores.append(f"sdist_size_mismatch:{nom}")
            err_tar = _validar_tar_en_memoria(
                raw_src,
                etiqueta=rel_src,
                expected_name=nom,
                expected_version=meta_esp["version"],
            )
            if err_tar:
                errores.extend(f"nested_sdist_unsafe:{nom}:{e}" for e in err_tar)
            if lock_rt_parsed is not None:
                entry_lock = lock_rt_parsed.get(nom)
                if entry_lock is None or entry_lock.get("version") != meta_esp["version"]:
                    errores.append(f"lock_component_mismatch:{nom}")
                elif sha_src not in entry_lock.get("hashes", set()):
                    errores.append(f"sdist_hash_not_in_lock:{nom}")

        if nombres_vistos != set(COMPONENTES_COPYLEFT_BASE):
            faltan = sorted(set(COMPONENTES_COPYLEFT_BASE) - nombres_vistos)
            sobran = sorted(nombres_vistos - set(COMPONENTES_COPYLEFT_BASE))
            errores.append(f"incomplete_component_list:missing={faltan}:extra={sobran}")

    authenticity = "EXTERNAL_SHA256_VERIFIED" if expected_bundle_sha256 else "UNAUTHENTICATED_LOCAL_INTEGRITY_ONLY"
    return {
        "technical_bundle_valid": len(errores) == 0,
        "legal_certification": False,
        "public_distribution_satisfied": False,
        "bundle_authenticity": authenticity,
        "zip_sha256": zip_sha,
        "zip_bytes": zip_bytes,
        "manifest": manifest if not errores else None,
        "errors": errores,
    }


def _extraer_zip_seguro(
    ruta_zip: Path,
    destino: Path,
    *,
    max_entries: int = MAX_ARCHIVE_ENTRIES,
    max_bytes: int = MAX_ARCHIVE_UNCOMPRESSED_BYTES,
) -> list[str]:
    """Extrae un ZIP ya prevalidado sin permitir traversal, symlinks ni escape de destino."""
    errs = validar_archivo_comprimido_seguro(ruta_zip, max_entries=max_entries, max_total_bytes=max_bytes)
    if errs:
        raise RecombinacionError(f"ZIP rechazado por seguridad ({ruta_zip.name}): {errs[:5]}")

    destino.mkdir(parents=True, exist_ok=True)
    dest_res = destino.resolve()
    extraidos: list[str] = []
    with zipfile.ZipFile(ruta_zip, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            objetivo = (dest_res / info.filename).resolve()
            if dest_res not in objetivo.parents:
                raise RecombinacionError(f"Escape de directorio detectado: {info.filename}")
            objetivo.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, objetivo.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
            extraidos.append(info.filename)
    return extraidos


def _tag_compatible(tag: str, target_python_tag: str, target_platform: str) -> bool:
    partes = tag.strip().split("-")
    if len(partes) != 3:
        return False
    py_tag, abi_tag, plat_tag = partes
    py_ok = target_python_tag in py_tag.split(".") or "py3" in py_tag.split(".")
    abi_ok = abi_tag in ("none", "abi3", target_python_tag)
    plat_ok = plat_tag in ("any", target_platform)
    return py_ok and abi_ok and plat_ok


def inspeccionar_wheel_modificada(
    wheel_path: Path,
    *,
    expected_sha256: str | None = None,
    expected_versions: Mapping[str, str] | None = None,
    allow_different_version: bool = False,
    target_python_tag: str = "cp311",
    target_platform: str = "win_amd64",
) -> dict[str, Any]:
    """Valida una wheel LGPL modificada (PEP 427 completo, cobertura 100 % RECORD, versión y ABI, B02-08)."""
    if not wheel_path.is_file():
        raise RecombinacionError(f"Wheel no encontrada: {wheel_path}")
    verificar_sin_reparse_en_cadena(wheel_path, etiqueta="wheel")
    if wheel_path.suffix.lower() != ".whl":
        raise RecombinacionError(f"Archivo no es una wheel (.whl): {wheel_path.name}")

    wheel_sha, wheel_bytes = sha256_archivo(wheel_path)
    if expected_sha256 and wheel_sha.lower() != expected_sha256.strip().lower():
        raise RecombinacionError(
            f"SHA-256 de wheel {wheel_path.name} no coincide: actual={wheel_sha[:12]} esperado={expected_sha256[:12]}"
        )

    err_sec = validar_archivo_comprimido_seguro(wheel_path)
    if err_sec:
        raise RecombinacionError(f"Wheel insegura ({wheel_path.name}): {err_sec[:5]}")

    with zipfile.ZipFile(wheel_path, "r") as zf:
        nombres = [i.filename for i in zf.infolist() if not i.is_dir()]
        dist_infos = sorted({n.split("/", 1)[0] for n in nombres if ".dist-info/" in n})
        if len(dist_infos) != 1:
            raise RecombinacionError(
                f"Wheel debe tener exactamente un directorio .dist-info coherente, encontrados {dist_infos}: {wheel_path.name}"
            )
        dist_info = dist_infos[0]
        meta_path = f"{dist_info}/METADATA"
        wheel_meta_path = f"{dist_info}/WHEEL"
        record_path = f"{dist_info}/RECORD"
        for req in (meta_path, wheel_meta_path, record_path):
            if req not in nombres:
                raise RecombinacionError(f"Falta {req} en wheel: {wheel_path.name}")

        # Parsear METADATA
        pkg_name = ""
        pkg_version = ""
        for linea in zf.read(meta_path).decode("utf-8", errors="strict").splitlines():
            if not linea.strip():
                break
            if linea.lower().startswith("name:"):
                pkg_name = linea.split(":", 1)[1].strip()
            elif linea.lower().startswith("version:"):
                pkg_version = linea.split(":", 1)[1].strip()
        norm_name = normalizar_pep503(pkg_name)
        if not norm_name or not pkg_version:
            raise RecombinacionError(f"METADATA sin Name o Version en {wheel_path.name}")
        if norm_name not in PAQUETES_LGPL_AUTORIZADOS:
            raise RecombinacionError(
                f"Paquete {norm_name!r} fuera de las 5 bibliotecas LGPL autorizadas: {sorted(PAQUETES_LGPL_AUTORIZADOS)}"
            )

        # Coherencia del nombre de directorio .dist-info con METADATA
        prefijo_dist = dist_info.removesuffix(".dist-info")
        if "-" not in prefijo_dist:
            raise RecombinacionError(f"Nombre .dist-info inválido en {wheel_path.name}: {dist_info}")
        di_name, di_ver = prefijo_dist.rsplit("-", 1)
        if normalizar_pep503(di_name) != norm_name or di_ver != pkg_version:
            raise RecombinacionError(f".dist-info ({dist_info}) no coincide con METADATA ({norm_name}=={pkg_version})")

        # Política de versión respecto del manifiesto del paquete
        if expected_versions and norm_name in expected_versions:
            ver_manifest = expected_versions[norm_name]
            if pkg_version != ver_manifest and not allow_different_version:
                raise RecombinacionError(
                    f"Versión de {norm_name} ({pkg_version}) difiere del manifiesto ({ver_manifest}); "
                    "use --allow-different-lgpl-version para habilitar cambio explícito de versión"
                )

        # Parsear WHEEL y comprobar tags ABI/plataforma
        tags: list[str] = []
        for linea in zf.read(wheel_meta_path).decode("utf-8", errors="strict").splitlines():
            if linea.lower().startswith("tag:"):
                tags.append(linea.split(":", 1)[1].strip())
        if not tags or not any(_tag_compatible(t, target_python_tag, target_platform) for t in tags):
            raise RecombinacionError(
                f"ABI/Tag incompatible en WHEEL ({tags}) para {target_python_tag}-{target_platform}: {wheel_path.name}"
            )

        # Cobertura 100 % y sin duplicados de RECORD (B02-08)
        record_raw = zf.read(record_path).decode("utf-8", errors="strict")
        reader = csv.reader(io.StringIO(record_raw))
        filas_record: dict[str, tuple[str, int]] = {}
        vistos_record: set[str] = set()
        for row in reader:
            if not row:
                continue
            if len(row) != 3:
                raise RecombinacionError(f"Fila RECORD malformada en {wheel_path.name}: {row!r}")
            rel_member, digest_field, size_field = row
            if rel_member in vistos_record:
                raise RecombinacionError(f"Entrada duplicada en RECORD ({rel_member}) en {wheel_path.name}")
            vistos_record.add(rel_member)
            if rel_member not in nombres:
                raise RecombinacionError(f"Entrada RECORD inexistente en wheel: {rel_member}")
            if rel_member == record_path:
                continue
            if not digest_field.startswith("sha256="):
                raise RecombinacionError(f"Falta digest sha256 en RECORD para {rel_member} ({wheel_path.name})")
            if not size_field.isdigit():
                raise RecombinacionError(
                    f"Tamaño inválido en RECORD para {rel_member} ({wheel_path.name}): {size_field!r}"
                )
            data = zf.read(rel_member)
            expected_size = int(size_field)
            if len(data) != expected_size:
                raise RecombinacionError(
                    f"Tamaño RECORD no coincide para {rel_member}: real={len(data)} != RECORD={expected_size}"
                )
            raw_digest = hashlib.sha256(data).digest()
            b64_actual = base64.urlsafe_b64encode(raw_digest).rstrip(b"=").decode("ascii")
            if digest_field.split("=", 1)[1] != b64_actual:
                raise RecombinacionError(f"Integridad RECORD falló para {rel_member} en {wheel_path.name}")
            filas_record[rel_member] = (raw_digest.hex(), expected_size)

        no_registrados = sorted(set(nombres) - vistos_record)
        if no_registrados:
            raise RecombinacionError(
                f"Wheel contiene archivos no registrados en RECORD ({wheel_path.name}): {no_registrados[:5]}"
            )

    return {
        "name": norm_name,
        "version": pkg_version,
        "wheel_path": str(wheel_path.resolve()),
        "wheel_filename": wheel_path.name,
        "wheel_sha256": wheel_sha,
        "wheel_bytes": wheel_bytes,
        "tags": tags,
        "dist_info": dist_info,
        "recorded_files": filas_record,
    }


def validar_colisiones_multi_wheel(wheels_info: Sequence[Mapping[str, Any]]) -> None:
    """Rechaza paquetes duplicados y colisiones de archivos entre múltiples wheels LGPL (B02-08)."""
    paquetes_vistos: set[str] = set()
    archivos_propietario: dict[str, str] = {}
    for info in wheels_info:
        nom = str(info["name"])
        if nom in paquetes_vistos:
            raise RecombinacionError(f"Wheel duplicada para el paquete LGPL {nom!r}")
        paquetes_vistos.add(nom)
        for rel in info.get("recorded_files", {}):
            rel_cf = str(rel).casefold()
            prev = archivos_propietario.get(rel_cf)
            if prev is not None:
                raise RecombinacionError(f"Colisión de archivos entre wheels LGPL ({prev} y {nom}): {rel}")
            archivos_propietario[rel_cf] = nom


def _entorno_subproceso_base_limpio(*, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Construye un entorno saneado para la sonda inicial y creación de venv (B02-13)."""
    prohibidas = {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV"}
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("PIP_", "SETUPTOOLS_SCM_PRETEND_VERSION")) and k.upper() not in prohibidas
    }
    env["PYTHONNOUSERSITE"] = "1"
    env["PIP_CONFIG_FILE"] = os.devnull
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PIP_NO_INPUT"] = "1"
    env["PIP_NO_CACHE_DIR"] = "1"
    if extra:
        env.update(extra)
    return env


def _entorno_subproceso_limpio(venv_dir: Path, *, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = _entorno_subproceso_base_limpio()
    scripts_dir = venv_dir / ("Scripts" if os.name == "nt" else "bin")
    env["VIRTUAL_ENV"] = str(venv_dir)
    env["PATH"] = str(scripts_dir) + os.pathsep + env.get("PATH", "")
    if extra:
        env.update(extra)
    return env


def _construir_cmd_instalar_lock(venv_py: Path, lock_name: str) -> list[str]:
    """Construye argv estricto para instalar lockfiles (B02-11): --require-hashes --no-deps --only-binary=:all:."""
    return [
        str(venv_py),
        "-m",
        "pip",
        "install",
        "--require-hashes",
        "--no-deps",
        "--only-binary=:all:",
        "-r",
        lock_name,
    ]


def _ejecutar(
    cmd: Sequence[str], *, cwd: Path, env: dict[str, str], etiqueta: str, timeout_s: int = 600
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        list(cmd),
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )
    if proc.returncode != 0:
        cola = (proc.stderr or proc.stdout or "")[-2000:]
        raise RecombinacionError(f"Falló {etiqueta} (rc={proc.returncode}): {cola}")
    return proc


def _verificar_interprete_objetivo(python_bin: Path) -> dict[str, str]:
    """Comprueba identidad real del intérprete (CPython 3.11.x Windows AMD64 64-bit) con entorno saneado (B02-13)."""
    if not python_bin.is_file():
        raise RecombinacionError(f"Intérprete Python no encontrado: {python_bin}")
    verificar_sin_reparse_en_cadena(python_bin, etiqueta="python_exe")
    env_sonda = _entorno_subproceso_base_limpio()
    proc = subprocess.run(
        [
            str(python_bin),
            "-I",
            "-c",
            (
                "import json, platform, sys; print(json.dumps({"
                "'major':sys.version_info[0],'minor':sys.version_info[1],'micro':sys.version_info[2],"
                "'version':platform.python_version(),'implementation':platform.python_implementation(),"
                "'system':platform.system(),'machine':platform.machine(),"
                "'bits':64 if sys.maxsize>2**32 else 32}))"
            ),
        ],
        env=env_sonda,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise RecombinacionError(f"No se pudo consultar identidad de Python ({python_bin}): {proc.stderr.strip()}")
    info = json.loads(proc.stdout)
    machine = str(info.get("machine", "")).upper()
    if (
        info.get("implementation") != "CPython"
        or info.get("system") != "Windows"
        or machine not in ("AMD64", "X86_64")
        or info.get("major") != 3
        or info.get("minor") != 11
        or info.get("bits") != 64
    ):
        raise RecombinacionError(
            f"Intérprete incompatible: se requiere CPython 3.11.x Windows AMD64 (64-bit), detectado {info}"
        )
    out = {k: str(v) for k, v in info.items()}
    out["compatibility_policy"] = "CPython 3.11.x Windows AMD64 (64-bit)"
    return out


def _verificar_instalacion_wheels_en_venv(venv_dir: Path, wheels_info: Sequence[Mapping[str, Any]]) -> None:
    """Verifica en site-packages que cada archivo RECORD de las wheels modificadas esté instalado con su hash exacto."""
    site_packages = venv_dir / ("Lib/site-packages" if os.name == "nt" else "lib/python3.11/site-packages")
    if not site_packages.is_dir():
        raise RecombinacionError(f"No se encontró site-packages en {site_packages}")
    for info in wheels_info:
        for rel, (exp_sha, exp_bytes) in info["recorded_files"].items():
            # Los .pyc generados no invalidan los archivos fuente/.pyd del RECORD
            instalado = site_packages / rel
            if not instalado.is_file():
                raise RecombinacionError(f"Archivo de wheel {info['name']} ausente tras instalación en venv: {rel}")
            act_sha, act_bytes = sha256_archivo(instalado)
            if act_sha != exp_sha or act_bytes != exp_bytes:
                raise RecombinacionError(
                    f"Contenido instalado difiere de la wheel {info['name']} en {rel}: "
                    f"venv={act_sha[:12]} != wheel={exp_sha[:12]}"
                )


def recombinar_desde_paquete(
    *,
    bundle_zip: Path,
    work_dir: Path,
    wheels_modificados: Sequence[tuple[Path, str | None]],
    expected_bundle_sha256: str | None = None,
    allow_unauthenticated_local_bundle: bool = False,
    allow_different_lgpl_version: bool = False,
    python_exe: Path | None = None,
    allow_unmodified_rebuild: bool = False,
    timeout_s: int = 600,
) -> dict[str, Any]:
    """Reconstruye ``SkyClawApp.exe`` (``onefile``) en un entorno aislado desde ``compliance-sources.zip``."""
    if not wheels_modificados and not allow_unmodified_rebuild:
        raise RecombinacionError(
            "Debe proporcionar al menos una wheel LGPL modificada (--wheel) o --allow-unmodified-rebuild."
        )
    if not expected_bundle_sha256 and not allow_unauthenticated_local_bundle:
        raise RecombinacionError(
            "Debe proporcionar --expected-bundle-sha256 (obtenido por canal confiable) para autenticar el paquete, "
            "o habilitar explícitamente --allow-unauthenticated-local-bundle para modo diagnóstico local no autenticado."
        )

    if work_dir.exists():
        raise RecombinacionError(f"El directorio de trabajo ya existe (salida exclusiva requerida): {work_dir}")
    verificar_sin_reparse_en_cadena(work_dir.parent, etiqueta="work_dir.parent")

    # 1. Prevalidar paquete acompañante antes de crear salidas o lanzar subprocesos (B02-07)
    res_pre = verificar_paquete_cumplimiento(
        bundle_zip,
        expected_bundle_sha256=expected_bundle_sha256,
    )
    if not res_pre["technical_bundle_valid"] or not isinstance(res_pre.get("manifest"), dict):
        raise RecombinacionError(f"Paquete acompañante inválido: {res_pre['errors'][:8]}")
    manifest = res_pre["manifest"]
    expected_versions = {normalizar_pep503(str(c["name"])): str(c["version"]) for c in manifest.get("components", [])}

    # 2. Prevalidar TODAS las wheels modificadas (cobertura RECORD, versión, ABI, colisiones 1..N) antes de crear salidas
    wheels_pre: list[dict[str, Any]] = []
    for whl_path, exp_sha in wheels_modificados:
        info = inspeccionar_wheel_modificada(
            whl_path,
            expected_sha256=exp_sha,
            expected_versions=expected_versions,
            allow_different_version=allow_different_lgpl_version,
        )
        wheels_pre.append(info)
    validar_colisiones_multi_wheel(wheels_pre)

    # 3. Crear work_dir exclusivo y copiar snapshot privado de bundle + wheels (mitiga TOCTOU)
    work_dir.mkdir(parents=True, exist_ok=False)
    try:
        snapshot_dir = work_dir / "_private_snapshot"
        snapshot_dir.mkdir()
        bundle_snap = snapshot_dir / bundle_zip.name
        shutil.copy2(bundle_zip, bundle_snap)
        res_snap = verificar_paquete_cumplimiento(
            bundle_snap,
            expected_bundle_sha256=res_pre["zip_sha256"],
        )
        if not res_snap["technical_bundle_valid"]:
            raise RecombinacionError(f"Snapshot privado del bundle cambió durante la copia: {res_snap['errors']}")

        wheels_snap_info: list[dict[str, Any]] = []
        for idx, info in enumerate(wheels_pre):
            src_w = Path(info["wheel_path"])
            dst_dir = snapshot_dir / f"wheel_{idx:02d}"
            dst_dir.mkdir(parents=True, exist_ok=True)
            dst_w = dst_dir / src_w.name
            shutil.copy2(src_w, dst_w)
            snap_info = inspeccionar_wheel_modificada(
                dst_w,
                expected_sha256=info["wheel_sha256"],
                expected_versions=expected_versions,
                allow_different_version=allow_different_lgpl_version,
            )
            wheels_snap_info.append(snap_info)

        # 4. Extraer paquete y app_source desde el snapshot privado
        bundle_dir = work_dir / "bundle"
        _extraer_zip_seguro(bundle_snap, bundle_dir)

        profile = str(manifest["profile"])
        app_version = str(manifest["app_version"])
        lock_name = _PERFIL_A_LOCK[profile]

        app_zip = bundle_dir / str(manifest["app_source_archive"])
        app_dir = work_dir / "app_source"
        _extraer_zip_seguro(app_zip, app_dir)

        # 5. Verificar identidad real del intérprete y crear venv aislado con entorno saneado (B02-13)
        py_base = Path(python_exe) if python_exe else Path(sys.executable)
        py_info = _verificar_interprete_objetivo(py_base)

        venv_dir = work_dir / "venv"
        env_base_limpio = _entorno_subproceso_base_limpio()
        _ejecutar([str(py_base), "-I", "-m", "venv", str(venv_dir)], cwd=work_dir, env=env_base_limpio, etiqueta="venv")
        venv_py = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        env_limpio = _entorno_subproceso_limpio(venv_dir)

        # 6. Instalar build tools + runtime lock con --require-hashes --no-deps --only-binary=:all: (B02-11)
        _ejecutar(
            _construir_cmd_instalar_lock(venv_py, "requirements-build.lock"),
            cwd=app_dir,
            env=env_limpio,
            etiqueta="pip install requirements-build.lock",
            timeout_s=timeout_s,
        )
        _ejecutar(
            _construir_cmd_instalar_lock(venv_py, lock_name),
            cwd=app_dir,
            env=env_limpio,
            etiqueta=f"pip install {lock_name}",
            timeout_s=timeout_s,
        )

        if profile == "native-parallax" and os.name == "nt":
            _ejecutar(
                [str(venv_py), "-I", str(app_dir / "scripts" / "compilar_numpy_windows.py")],
                cwd=app_dir,
                env=env_limpio,
                etiqueta="numpy_windows_desde_fuente",
                timeout_s=max(timeout_s, 1200),
            )

        # 7. Instalar sky-claw editable sin aislamiento con SETUPTOOLS_SCM_PRETEND_VERSION acotado
        env_app = _entorno_subproceso_limpio(venv_dir, extra={"SETUPTOOLS_SCM_PRETEND_VERSION": app_version})
        _ejecutar(
            [str(venv_py), "-m", "pip", "install", "--no-deps", "--no-build-isolation", "-e", "."],
            cwd=app_dir,
            env=env_app,
            etiqueta="pip install -e . (sky-claw)",
            timeout_s=timeout_s,
        )

        # 8. Sustituir 1..N wheels LGPL modificadas desde snapshot privado (--no-deps --no-index --force-reinstall)
        for info in wheels_snap_info:
            _ejecutar(
                [
                    str(venv_py),
                    "-m",
                    "pip",
                    "install",
                    "--no-deps",
                    "--no-index",
                    "--force-reinstall",
                    info["wheel_path"],
                ],
                cwd=app_dir,
                env=env_limpio,
                etiqueta=f"pip install LGPL override {info['name']}",
                timeout_s=timeout_s,
            )

        # 9. Verificar integridad de dependencias y archivos instalados de TODAS las wheels sustituidas
        _ejecutar([str(venv_py), "-m", "pip", "check"], cwd=app_dir, env=env_limpio, etiqueta="pip check")
        if wheels_snap_info:
            _verificar_instalacion_wheels_en_venv(venv_dir, wheels_snap_info)

        # 10. Ejecutar PyInstaller onefile usando sky_claw.spec del snapshot
        dist_dir = work_dir / "dist"
        pyi_work = work_dir / "pyi_build"
        _ejecutar(
            [
                str(venv_py),
                "-m",
                "PyInstaller",
                "--clean",
                "--noconfirm",
                "--distpath",
                str(dist_dir),
                "--workpath",
                str(pyi_work),
                "sky_claw.spec",
            ],
            cwd=app_dir,
            env={**env_limpio, "SKYCLAW_BUILD_PROFILE": profile},
            etiqueta="PyInstaller sky_claw.spec",
            timeout_s=timeout_s,
        )
        exe_out = dist_dir / "SkyClawApp.exe"
        if not exe_out.is_file():
            raise RecombinacionError(f"PyInstaller no generó {exe_out}")
        exe_sha, exe_bytes = sha256_archivo(exe_out)

        # 11. Smoke test oficial y --export-licenses en salida exclusiva
        smoke_script = app_dir / "scripts" / "smoke_frozen_executable.py"
        if not smoke_script.is_file():
            raise RecombinacionError("Falta el smoke del ejecutable en las fuentes")
        _ejecutar(
            [str(venv_py), str(smoke_script), str(exe_out), "--profile", profile],
            cwd=app_dir,
            env=env_limpio,
            etiqueta="smoke_frozen_executable.py",
            timeout_s=180,
        )

        lic_export = work_dir / "exported_licenses"
        _ejecutar(
            [str(exe_out), "--export-licenses", str(lic_export)],
            cwd=work_dir,
            env=env_limpio,
            etiqueta="SkyClawApp.exe --export-licenses",
            timeout_s=120,
        )
        exported_files = sum(1 for p in lic_export.rglob("*") if p.is_file())
        if exported_files == 0:
            raise RecombinacionError("--export-licenses no exportó archivos de licencia")

        # Re-hash final del EXE tras smoke y export para asegurar estabilidad post-promoción
        exe_sha_final, exe_bytes_final = sha256_archivo(exe_out)
        if exe_sha_final != exe_sha or exe_bytes_final != exe_bytes:
            raise RecombinacionError("El ejecutable cambió tras las verificaciones post-build")

        reporte: dict[str, Any] = {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "build_label": "EXPERIMENTAL_USER_MODIFIED" if wheels_snap_info else "UNMODIFIED_CLEAN_REBUILD",
            "certifiable_official_build": False,
            "legal_certification": False,
            "bundle_authenticity": res_pre["bundle_authenticity"],
            "interpreter": py_info,
            "profile": profile,
            "app_version": app_version,
            "commit_sha": manifest["commit_sha"],
            "baseline_exe_sha256": manifest["exe_sha256"],
            "bundle_zip_sha256": res_pre["zip_sha256"],
            "recombined_exe_path": str(exe_out),
            "recombined_exe_sha256": exe_sha_final,
            "recombined_exe_bytes": exe_bytes_final,
            "smoke_passed": True,
            "export_licenses_files": exported_files,
            "overridden_lgpl_wheels": [
                {
                    "name": i["name"],
                    "version": i["version"],
                    "wheel_sha256": i["wheel_sha256"],
                    "tags": i["tags"],
                    "verified_record_files": len(i["recorded_files"]),
                }
                for i in wheels_snap_info
            ],
        }
        (work_dir / "recombination_report.json").write_text(
            json.dumps(reporte, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return reporte
    except Exception as exc:
        # En fallo no emitir reporte exitoso; registrar estado explícito de fallo en el work_dir creado por nosotros
        with contextlib.suppress(OSError):
            (work_dir / "recombination_failed.json").write_text(
                json.dumps(
                    {
                        "timestamp_utc": datetime.now(UTC).isoformat(),
                        "status": "FAILED",
                        "legal_certification": False,
                        "error": str(exc),
                    },
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
        raise


def _parsear_arg_wheel(raw: str) -> tuple[Path, str | None]:
    if "=" in raw:
        ruta_s, sha_s = raw.rsplit("=", 1)
        if _SHA256_RE.fullmatch(sha_s.strip().lower()):
            return Path(ruta_s), sha_s.strip().lower()
    return Path(raw), None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Recombina 1..N ruedas LGPL modificadas en SkyClawApp.exe onefile desde compliance-sources.zip."
    )
    parser.add_argument("--bundle", type=Path, required=True, help="Ruta a SkyClawApp-*-compliance-sources.zip.")
    parser.add_argument(
        "--expected-bundle-sha256",
        type=str,
        default=None,
        help="SHA-256 externo esperado del ZIP acompañante (autenticidad/origen confiable).",
    )
    parser.add_argument(
        "--allow-unauthenticated-local-bundle",
        action="store_true",
        help="Modo diagnóstico local: permite operar sin --expected-bundle-sha256 (integridad interna no autenticada).",
    )
    parser.add_argument("--work-dir", type=Path, required=True, help="Directorio nuevo y exclusivo de reconstrucción.")
    parser.add_argument(
        "--wheel",
        action="append",
        default=[],
        help="Ruta a wheel LGPL modificada (puede repetirse 1..N; admite sufijo =<sha256>).",
    )
    parser.add_argument(
        "--allow-different-lgpl-version",
        action="store_true",
        help="Permite explícitamente instalar una versión LGPL distinta a la fijada en compliance_manifest.json.",
    )
    parser.add_argument(
        "--allow-unmodified-rebuild",
        action="store_true",
        help="Permite reconstrucción limpia sin sustituir wheels LGPL.",
    )
    parser.add_argument("--python", type=Path, default=None, help="Intérprete Python 3.11 base opcional.")
    args = parser.parse_args(list(argv) if argv is not None else None)

    wheels = [_parsear_arg_wheel(w) for w in args.wheel]
    try:
        reporte = recombinar_desde_paquete(
            bundle_zip=args.bundle,
            work_dir=args.work_dir,
            wheels_modificados=wheels,
            expected_bundle_sha256=args.expected_bundle_sha256,
            allow_unauthenticated_local_bundle=args.allow_unauthenticated_local_bundle,
            allow_different_lgpl_version=args.allow_different_lgpl_version,
            python_exe=args.python,
            allow_unmodified_rebuild=args.allow_unmodified_rebuild,
        )
    except RecombinacionError as exc:
        print(f"ERROR FAIL-CLOSED: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(reporte, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
