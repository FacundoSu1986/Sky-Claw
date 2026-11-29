"""Empaquetador y verificador fail-closed de fuentes copyleft LGPL/MPL (PR-LIC-02).

Consume las salidas reales de PR-LIC-03A/03B (``build_manifest.json``, ``inventory.json``,
``reconciliation_report.json``, ``sbom.spdx.json``) y los lockfiles fijados para ensamblar
``SkyClawApp-<version>-<profile>-compliance-sources.zip`` sin duplicar el parseo de CArchive/PYZ
ni relajar las puertas de seguridad o jurídicas.

Usa exclusivamente la biblioteca estándar de Python.
"""

from __future__ import annotations

import argparse
import hashlib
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
EXIT_OK = 0
EXIT_FAIL_CLOSED = 1
EXIT_ERROR = 2

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
_PIN_EXACTO_RE = re.compile(r"^([A-Za-z0-9_.\-]+)==([^\s;\\]+)")
_HASH_SHA256_RE = re.compile(r"--hash=sha256:([0-9a-fA-F]{64})")
_NOMBRES_RESERVADOS_WIN = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_SEGMENTOS_PROHIBIDOS = frozenset(
    {
        ".venv",
        "venv",
        "skyrim",
        "skyrim special edition",
        "mod organizer",
        "mod organizer 2",
        "mo2",
        "golden master",
        "windows",
        "program files",
        "program files (x86)",
        "system32",
    }
)
_PATRONES_URL_MUTABLE = (
    "/tree/main",
    "/tree/master",
    "/heads/main",
    "/heads/master",
    "branch=main",
    "branch=master",
)
_PERFIL_A_LOCK: dict[str, str] = {
    "base": "requirements.lock",
    "native-parallax": "requirements-native-parallax.lock",
}
_PERMISIVAS_OR_CONOCIDAS = frozenset({"Apache-2.0", "MIT", "BSD-2-Clause", "BSD-3-Clause", "ISC", "PSF-2.0", "0BSD"})
_PREFIJOS_COPYLEFT = ("LGPL-", "GPL-", "AGPL-", "MPL-", "EUPL-", "EPL-", "CDDL-")

#: Catálogo canónico de los 9 componentes copyleft efectivamente redistribuidos (base y native-parallax).
COMPONENTES_COPYLEFT_REQUERIDOS: dict[str, dict[str, Any]] = {
    "py7zr": {
        "version": "1.1.3",
        "grupo": "LGPL-2.1-or-later",
        "licencia_concluida": "LGPL-2.1-or-later",
        "es_pure_python": True,
        "relink_requerido": True,
        "archivos_cubiertos": "Paquete completo py7zr (pure Python)",
        "correspondencia": "DEMONSTRATED_PURE_PYTHON_AND_RECOMBINATION",
        "avisos_vendorizados": "LICENSE (LGPL-2.1-or-later)",
    },
    "multivolumefile": {
        "version": "0.2.3",
        "grupo": "LGPL-2.1-or-later",
        "licencia_concluida": "LGPL-2.1-or-later",
        "es_pure_python": True,
        "relink_requerido": True,
        "archivos_cubiertos": "Paquete completo multivolumefile (pure Python)",
        "correspondencia": "DEMONSTRATED_PURE_PYTHON_AND_RECOMBINATION",
        "avisos_vendorizados": "LICENSE (LGPL-2.1-or-later)",
    },
    "pybcj": {
        "version": "1.0.7",
        "grupo": "LGPL-2.1-or-later",
        "licencia_concluida": "LGPL-2.1-or-later",
        "es_pure_python": False,
        "relink_requerido": True,
        "archivos_cubiertos": "bcj + extensión C _bcj.cp311-win_amd64.pyd (6 archivos C/H)",
        "correspondencia": "DEMONSTRATED_MSVC_COMPILE_AND_RECOMBINATION",
        "avisos_vendorizados": "LICENSE (LGPL-2.1-or-later; Bra* 7-zip)",
    },
    "inflate64": {
        "version": "1.0.4",
        "grupo": "LGPL-2.1-or-later",
        "licencia_concluida": "LGPL-2.1-or-later",
        "es_pure_python": False,
        "relink_requerido": True,
        "archivos_cubiertos": "inflate64 + extensión C _inflate64.cp311-win_amd64.pyd (17 archivos C/H)",
        "correspondencia": "DEMONSTRATED_MSVC_COMPILE_AND_RECOMBINATION",
        "avisos_vendorizados": "COPYING (LGPL-2.1-or-later) + docs/LICENSES.txt (Zlib)",
    },
    "pyppmd": {
        "version": "1.3.1",
        "grupo": "LGPL-2.1-or-later",
        "licencia_concluida": "LGPL-2.1-or-later",
        "es_pure_python": False,
        "relink_requerido": True,
        "archivos_cubiertos": "pyppmd + extensión C _ppmd.cp311-win_amd64.pyd (18 archivos C/H)",
        "correspondencia": "DEMONSTRATED_MSVC_COMPILE_AND_RECOMBINATION",
        "avisos_vendorizados": "LICENSE (LGPL-2.1-or-later) + docs/license_notices.rst (7-zip/p7zip + pyzstd BSD-3-Clause)",
    },
    "bidict": {
        "version": "0.23.1",
        "grupo": "MPL-2.0",
        "licencia_concluida": "MPL-2.0",
        "es_pure_python": True,
        "relink_requerido": False,
        "archivos_cubiertos": "Paquete completo bidict (pure Python)",
        "correspondencia": "DEMONSTRATED_PURE_PYTHON",
        "avisos_vendorizados": "LICENSE (MPL-2.0)",
    },
    "certifi": {
        "version": "2026.10.19",
        "grupo": "MPL-2.0",
        "licencia_concluida": "MPL-2.0",
        "es_pure_python": True,
        "relink_requerido": False,
        "archivos_cubiertos": "Paquete completo certifi + certifi/cacert.pem",
        "correspondencia": "DEMONSTRATED_PURE_PYTHON_AND_PEM",
        "avisos_vendorizados": "LICENSE (MPL-2.0 / Mozilla CA Store)",
    },
    "grpcio": {
        "version": "1.80.0",
        "grupo": "MPL-2.0",
        "licencia_concluida": "Apache-2.0 AND BSD-3-Clause AND MPL-2.0",
        "es_pure_python": False,
        "relink_requerido": False,
        "archivos_cubiertos": "Archivo MPL-2.0: etc/roots.pem (sdist completo entregado por simplicidad y preservación de avisos)",
        "correspondencia": "DEMONSTRATED_MPL_FILE_AND_PYPI_PROVENANCE_SDIST",
        "avisos_vendorizados": "LICENSE consolidado (30,191 B: Apache-2.0 + BSD-3-Clause + MPL-2.0)",
    },
    "orjson": {
        "version": "3.11.9",
        "grupo": "MPL-2.0",
        "licencia_concluida": "MPL-2.0 AND (Apache-2.0 OR MIT)",
        "es_pure_python": False,
        "relink_requerido": False,
        "archivos_cubiertos": "73/88 archivos src/*.rs bajo MPL-2.0 + 34 crates externos permisivos vendorizados en include/cargo/",
        "correspondencia": "DEMONSTRATED_FILE_LEVEL_AND_CARGO_LOCK_AUDIT",
        "avisos_vendorizados": "LICENSE-MPL-2.0 + LICENSE-APACHE + LICENSE-MIT + 71 avisos en include/cargo/",
    },
}

_BLOQUEOS_LEGALES_RETENIDOS: tuple[str, ...] = (
    "B-LIC02-03:pending_legal_review_lgpl_mpl_delivery",
    "PR-LIC-04:9_frontend_pending_documentary_evidence",
    "PR-LIC-04:skyclaw_mo2_bridge_plugin_boundary",
    "PR-LIC-04:gui_ai_images_and_ms_windows_runtime",
    "SEPARATE:auto_parallax_regla_clean_room",
    "SEPARATE:historical_releases_remediation",
    "HOLD:GPL_MIGRATION_HOLD=ACTIVO",
    "HOLD:RELEASE_PUBLICATION_HOLD=ACTIVO",
)


class EmpaquetadoCopyleftError(ValueError):
    """Error fail-closed durante el empaquetado o verificación del paquete copyleft."""


def _normalizar_pep503(nombre: str) -> str:
    return re.sub(r"[-_.]+", "-", nombre).lower()


def _sha256_archivo(ruta: Path) -> tuple[str, int]:
    resumen = hashlib.sha256()
    total = 0
    with ruta.open("rb") as fh:
        while bloque := fh.read(1024 * 1024):
            resumen.update(bloque)
            total += len(bloque)
    return resumen.hexdigest(), total


def _cargar_json_estricto(datos: bytes) -> Any:
    """Parsea JSON rechazando claves duplicadas (B02-03)."""

    def _sin_duplicados(pares: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for k, v in pares:
            if k in obj:
                raise EmpaquetadoCopyleftError(f"Clave JSON duplicada prohibida: {k!r}")
            obj[k] = v
        return obj

    try:
        return json.loads(datos.decode("utf-8"), object_pairs_hook=_sin_duplicados)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EmpaquetadoCopyleftError(f"JSON malformado o no UTF-8: {exc}") from exc


def _es_int_estricto(valor: Any) -> bool:
    return isinstance(valor, int) and not isinstance(valor, bool)


def _es_reparse_o_symlink(ruta: Path) -> bool:
    if ruta.is_symlink():
        return True
    try:
        st = os.lstat(ruta)
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(attrs & reparse_flag)


def _verificar_sin_reparse_en_cadena(ruta: Path, *, etiqueta: str) -> None:
    abs_raw = Path(os.path.abspath(str(ruta)))
    for cand in (abs_raw, *abs_raw.parents):
        if _es_reparse_o_symlink(cand):
            raise EmpaquetadoCopyleftError(f"Ruta de {etiqueta} contiene symlink/junction/reparse: {cand}")
        if cand == cand.parent:
            break


def validar_ruta_destino_exclusiva(ruta: Path, repo_root: Path, *, etiqueta: str = "out_dir") -> Path:
    """Rechaza destinos preexistentes, dentro del repo, con reparse points o segmentos prohibidos."""
    if not str(ruta).strip():
        raise EmpaquetadoCopyleftError(f"Ruta de {etiqueta} vacía")
    _verificar_sin_reparse_en_cadena(ruta, etiqueta=etiqueta)
    resuelta = ruta.resolve()
    repo_res = repo_root.resolve()
    if resuelta == resuelta.parent or resuelta == Path.home().resolve():
        raise EmpaquetadoCopyleftError(f"Ruta de {etiqueta} prohibida (raíz/HOME): {resuelta}")
    if resuelta == repo_res or repo_res in resuelta.parents:
        raise EmpaquetadoCopyleftError(f"Ruta de {etiqueta} prohibida dentro del checkout del repo: {resuelta}")
    partes_low = {p.casefold() for p in resuelta.parts}
    prohibidas = partes_low & _SEGMENTOS_PROHIBIDOS
    if prohibidas:
        raise EmpaquetadoCopyleftError(
            f"Ruta de {etiqueta} contiene segmentos prohibidos {sorted(prohibidas)}: {resuelta}"
        )
    if resuelta.exists():
        raise EmpaquetadoCopyleftError(f"El destino {etiqueta} ya existe (se exige ruta nueva exclusiva): {resuelta}")
    return resuelta


def _validar_nombre_miembro_archivo(nombre: str, *, max_depth: int = 24) -> str | None:
    """Valida una ruta interna de ZIP/TAR rechazando traversal, ADS, backslashes y nombres reservados."""
    if not nombre or "\x00" in nombre or "\\" in nombre or ":" in nombre:
        return f"unsafe_member_path:{nombre!r}"
    if nombre.startswith(("/", "~")):
        return f"absolute_member_path:{nombre!r}"
    partes = [p for p in nombre.rstrip("/").split("/") if p != ""]
    if not partes:
        return None
    if len(partes) > max_depth:
        return f"max_depth_exceeded:{nombre!r}"
    for parte in partes:
        if parte in (".", ".."):
            return f"path_traversal:{nombre!r}"
        if parte.endswith((" ", ".")):
            return f"trailing_dot_or_space:{nombre!r}"
        base_up = parte.split(".", 1)[0].upper()
        if base_up in _NOMBRES_RESERVADOS_WIN:
            return f"reserved_name:{nombre!r}"
    return None


def validar_archivo_comprimido_seguro(
    ruta_archivo: Path,
    *,
    max_entries: int = 20_000,
    max_total_bytes: int = 512 * 1024 * 1024,
    max_depth: int = 24,
    max_ratio: float = 200.0,
) -> list[str]:
    """Valida un ZIP o TAR.GZ contra traversal, enlaces, colisiones, duplicados y zip-bombs (B02-03)."""
    errores: list[str] = []
    if not ruta_archivo.is_file():
        return [f"missing_archive:{ruta_archivo}"]

    suf = ruta_archivo.name.lower()
    vistos_norm: set[str] = set()
    dirs_norm: set[str] = set()
    total_uncomp = 0
    total_comp = 0

    if suf.endswith((".zip", ".whl")):
        try:
            with zipfile.ZipFile(ruta_archivo, "r") as zf:
                infos = zf.infolist()
                if len(infos) > max_entries:
                    errores.append(f"max_entries_exceeded:{len(infos)}>{max_entries}")
                    return errores
                for info in infos:
                    nombre = info.filename
                    err_path = _validar_nombre_miembro_archivo(nombre, max_depth=max_depth)
                    if err_path:
                        errores.append(err_path)
                        continue
                    # Rechazar symlinks Unix embebidos en external_attr
                    modo_unix = (info.external_attr >> 16) & 0o170000
                    if modo_unix == stat.S_IFLNK:
                        errores.append(f"unsafe_link:{nombre}")
                        continue
                    if info.is_dir():
                        dirs_norm.add(nombre.rstrip("/").casefold())
                        continue
                    clave = nombre.casefold()
                    if clave in vistos_norm:
                        errores.append(f"case_collision_or_duplicate:{nombre}")
                    if clave in dirs_norm:
                        errores.append(f"file_dir_conflict:{nombre}")
                    partes = nombre.split("/")
                    for idx in range(1, len(partes)):
                        pref = "/".join(partes[:idx]).casefold()
                        if pref in vistos_norm:
                            errores.append(f"file_dir_conflict:{nombre}")
                        dirs_norm.add(pref)
                    vistos_norm.add(clave)
                    total_uncomp += info.file_size
                    total_comp += max(1, info.compress_size)
                    if total_uncomp > max_total_bytes:
                        errores.append(f"max_total_bytes_exceeded:{total_uncomp}>{max_total_bytes}")
                        break
                    if info.file_size > 1024 * 1024 and (info.file_size / max(1, info.compress_size)) > max_ratio:
                        errores.append(f"zip_bomb_ratio_exceeded:{nombre}")
        except zipfile.BadZipFile as exc:
            errores.append(f"bad_zip:{exc}")
    elif suf.endswith((".tar.gz", ".tgz")):
        try:
            with tarfile.open(ruta_archivo, "r:gz") as tf:
                members = tf.getmembers()
                if len(members) > max_entries:
                    errores.append(f"max_entries_exceeded:{len(members)}>{max_entries}")
                    return errores
                for m in members:
                    nombre = m.name
                    err_path = _validar_nombre_miembro_archivo(nombre, max_depth=max_depth)
                    if err_path:
                        errores.append(err_path)
                        continue
                    if m.issym() or m.islnk() or m.isdev() or m.isfifo():
                        errores.append(f"unsafe_link_or_special:{nombre}")
                        continue
                    if m.isdir():
                        dirs_norm.add(nombre.rstrip("/").casefold())
                        continue
                    clave = nombre.casefold()
                    if clave in vistos_norm:
                        errores.append(f"case_collision_or_duplicate:{nombre}")
                    vistos_norm.add(clave)
                    total_uncomp += max(0, m.size)
                    if total_uncomp > max_total_bytes:
                        errores.append(f"max_total_bytes_exceeded:{total_uncomp}>{max_total_bytes}")
                        break
        except (tarfile.TarError, OSError) as exc:
            errores.append(f"bad_tar:{exc}")
    else:
        errores.append(f"unsupported_archive_format:{ruta_archivo.name}")

    return errores


def parsear_lockfile(ruta: Path) -> dict[str, dict[str, Any]]:
    """Parsea un lockfile con pines exactos ``==`` y conjunto de hashes ``sha256``."""
    bloques: list[str] = []
    acum = ""
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        s = linea.strip()
        if not s or s.startswith("#"):
            if acum:
                bloques.append(acum)
                acum = ""
            continue
        if s.endswith("\\"):
            acum += " " + s[:-1].strip()
        else:
            acum += " " + s
            bloques.append(acum.strip())
            acum = ""
    if acum:
        bloques.append(acum.strip())

    salida: dict[str, dict[str, Any]] = {}
    for b in bloques:
        if b.startswith(("-r ", "-c ", "--")):
            continue
        m = _PIN_EXACTO_RE.match(b)
        if not m:
            continue
        pkg = _normalizar_pep503(m.group(1))
        ver = m.group(2)
        hashes = {h.lower() for h in _HASH_SHA256_RE.findall(b)}
        salida[pkg] = {"version": ver, "hashes": hashes}
    return salida


def _clasificar_expresion_spdx(expr: str) -> str:
    """Clasifica una expresión SPDX distinguiendo AND, OR y WITH (sin búsqueda ingenua de substrings)."""
    s = expr.strip()
    if not s or s in ("NOASSERTION", "NONE"):
        return "NOASSERTION"
    if "PyInstaller-Bootloader-Exception" in s or "Bootloader-exception" in s:
        return "BOOTLOADER_EXCEPTION"

    # Dividir por conjunciones top-level AND (respetando paréntesis simples)
    terminos_and: list[str] = []
    prof = 0
    inicio = 0
    i = 0
    while i < len(s):
        if s[i] == "(":
            prof += 1
        elif s[i] == ")":
            prof = max(0, prof - 1)
        elif prof == 0 and s[i : i + 5] == " AND ":
            terminos_and.append(s[inicio:i].strip())
            inicio = i + 5
            i += 4
        i += 1
    terminos_and.append(s[inicio:].strip())

    requiere_lgpl = False
    requiere_mpl = False
    requiere_otro_copyleft = False
    tiene_or_permisivo = False

    for term in terminos_and:
        limpio = term.strip()
        while limpio.startswith("(") and limpio.endswith(")"):
            limpio = limpio[1:-1].strip()
        opciones_or = [op.strip() for op in limpio.split(" OR ")]
        if len(opciones_or) > 1 and any(op in _PERMISIVAS_OR_CONOCIDAS for op in opciones_or):
            # Si alguna alternativa OR es permisiva conocida, no obliga copyleft (p. ej. Apache-2.0 OR MPL-2.0)
            if any(op.startswith(_PREFIJOS_COPYLEFT) for op in opciones_or):
                tiene_or_permisivo = True
            continue
        for op in opciones_or:
            if op.startswith("LGPL-"):
                requiere_lgpl = True
            elif op.startswith("MPL-"):
                requiere_mpl = True
            elif op.startswith(_PREFIJOS_COPYLEFT):
                requiere_otro_copyleft = True

    if requiere_lgpl:
        return "LGPL_REQUIRED"
    if requiere_mpl:
        return "MPL_REQUIRED"
    if requiere_otro_copyleft:
        return "OTHER_COPYLEFT_REQUIRED"
    if tiene_or_permisivo:
        return "DUAL_OR_PERMISSIVE_ELECTABLE"
    return "PERMISSIVE_OR_OTHER"


def censar_componentes_copyleft(
    manifiesto_pr_lic_01: Mapping[str, Any],
    lock_base_path: Path,
    lock_np_path: Path,
) -> dict[str, Any]:
    """Censa todos los componentes copyleft desde manifest.json y ambos locks (AT-07)."""
    lock_base = parsear_lockfile(lock_base_path)
    lock_np = parsear_lockfile(lock_np_path)

    errores: list[str] = []
    lgpl: dict[str, str] = {}
    mpl: dict[str, str] = {}
    duales_or: list[str] = []
    excepciones_build: list[str] = []
    no_cubiertos: list[str] = []

    for comp in manifiesto_pr_lic_01.get("components", []):
        cid = str(comp.get("component_id", ""))
        ctype = str(comp.get("type", ""))
        nombre = _normalizar_pep503(str(comp.get("name", cid)))
        ver = str(comp.get("version", ""))
        expr = str(comp.get("license_concluded", ""))
        clase = _clasificar_expresion_spdx(expr)

        if clase == "BOOTLOADER_EXCEPTION":
            excepciones_build.append(cid)
            continue
        if clase == "DUAL_OR_PERMISSIVE_ELECTABLE":
            duales_or.append(cid)
            continue
        if clase in ("LGPL_REQUIRED", "MPL_REQUIRED", "OTHER_COPYLEFT_REQUIRED"):
            if ctype != "pypi_package":
                no_cubiertos.append(f"{cid}:{expr}")
                errores.append(f"Componente copyleft no-PyPI fuera de cobertura del paquete: {cid} ({expr})")
                continue
            if clase == "LGPL_REQUIRED":
                lgpl[nombre] = ver
            elif clase == "MPL_REQUIRED":
                mpl[nombre] = ver
            else:
                no_cubiertos.append(f"{cid}:{expr}")
                errores.append(f"Componente copyleft no clasificado LGPL/MPL: {cid} ({expr})")
                continue

            if nombre not in COMPONENTES_COPYLEFT_REQUERIDOS:
                errores.append(
                    f"Nuevo componente copyleft no cubierto en COMPONENTES_COPYLEFT_REQUERIDOS: {nombre}=={ver} ({expr})"
                )
            else:
                esperado = COMPONENTES_COPYLEFT_REQUERIDOS[nombre]
                if ver != esperado["version"]:
                    errores.append(f"Drift de versión para {nombre}: manifest={ver} != catálogo={esperado['version']}")
                if expr != esperado["licencia_concluida"]:
                    errores.append(
                        f"Drift de expresión SPDX para {nombre}: manifest={expr!r} != catálogo={esperado['licencia_concluida']!r}"
                    )
                for lock_tag, lmap in (("base", lock_base), ("native-parallax", lock_np)):
                    if nombre not in lmap:
                        errores.append(f"Componente copyleft {nombre} ausente en lock {lock_tag}")
                    elif lmap[nombre]["version"] != ver:
                        errores.append(
                            f"Versión en lock {lock_tag} difiere para {nombre}: {lmap[nombre]['version']} != {ver}"
                        )

    requeridos_detectados = set(lgpl) | set(mpl)
    faltantes_en_manifest = sorted(set(COMPONENTES_COPYLEFT_REQUERIDOS) - requeridos_detectados)
    for fpkg in faltantes_en_manifest:
        errores.append(f"Componente esperado en catálogo ausente o reclasificado en manifest.json: {fpkg}")

    return {
        "lgpl": lgpl,
        "mpl": mpl,
        "requeridos_en_paquete": sorted(requeridos_detectados),
        "duales_or_con_eleccion_permisiva": sorted(duales_or),
        "excepciones_bootloader_build": sorted(excepciones_build),
        "no_cubiertos": sorted(no_cubiertos),
        "errores": errores,
    }


def validar_identidad_build(
    build_manifest: Mapping[str, Any],
    inventory: Mapping[str, Any],
    reconciliation_report: Mapping[str, Any],
    sbom: Mapping[str, Any],
    *,
    perfil: str,
    repo_root: Path,
) -> dict[str, Any]:
    """Valida consistencia estricta entre artefactos 03A/03B y el perfil solicitado (B02-01)."""
    if perfil not in _PERFIL_A_LOCK:
        raise EmpaquetadoCopyleftError(f"Perfil no soportado: {perfil!r}")

    verdict = build_manifest.get("verdict", {})
    if not verdict.get("technical_build_valid", False):
        raise EmpaquetadoCopyleftError("El build controlado 03B no tiene technical_build_valid=True")
    if not verdict.get("certifiable_controlled_build", False):
        raise EmpaquetadoCopyleftError("El build controlado 03B no es certifiable_controlled_build=True")

    if build_manifest.get("profile") != perfil:
        raise EmpaquetadoCopyleftError(
            f"Mezcla de perfiles: build_manifest={build_manifest.get('profile')!r} != {perfil!r}"
        )

    git_info = build_manifest.get("git", {})
    commit = str(git_info.get("commit", ""))
    tree = str(git_info.get("tree", ""))
    if not _SHA1_RE.fullmatch(commit) or not git_info.get("source_tree_clean", False):
        raise EmpaquetadoCopyleftError(f"Identidad Git inválida o árbol sucio en build_manifest: commit={commit!r}")

    exe_info = build_manifest.get("artifacts", {}).get("exe", {})
    exe_sha = str(exe_info.get("sha256", ""))
    exe_bytes = exe_info.get("bytes")
    if not _SHA256_RE.fullmatch(exe_sha) or not _es_int_estricto(exe_bytes) or exe_bytes <= 0:
        raise EmpaquetadoCopyleftError("Metadatos de EXE inválidos en build_manifest.json")

    inv_exe = inventory.get("exe")
    inv_sha = str(inv_exe.get("sha256", "")) if isinstance(inv_exe, Mapping) else ""
    if inv_sha != exe_sha:
        raise EmpaquetadoCopyleftError(
            f"Mezcla de EXE: inventory.exe.sha256={inv_sha[:12]} != build_manifest={exe_sha[:12]}"
        )

    rec_exe = reconciliation_report.get("exe")
    rec_sha = str(rec_exe.get("sha256", "")) if isinstance(rec_exe, Mapping) else ""
    if rec_sha != exe_sha:
        raise EmpaquetadoCopyleftError(
            f"Mezcla de EXE: reconciliation_report.exe.sha256={rec_sha[:12]} != build_manifest={exe_sha[:12]}"
        )

    if str(sbom.get("spdxVersion", "")) != "SPDX-2.3":
        raise EmpaquetadoCopyleftError(f"SBOM no es SPDX-2.3: {sbom.get('spdxVersion')!r}")

    # Verificar que los lockfiles del build coincidan con los actuales del repo
    lock_rt_name = _PERFIL_A_LOCK[perfil]
    lock_rt_sha_actual, _ = _sha256_archivo(repo_root / lock_rt_name)
    lock_bd_sha_actual, _ = _sha256_archivo(repo_root / "requirements-build.lock")
    lock_rt_bm = str(build_manifest.get("lockfiles", {}).get("runtime", {}).get("sha256", ""))
    lock_bd_bm = str(build_manifest.get("lockfiles", {}).get("build", {}).get("sha256", ""))
    if lock_rt_bm != lock_rt_sha_actual:
        raise EmpaquetadoCopyleftError(f"Drift de {lock_rt_name}: build_manifest != repo actual")
    if lock_bd_bm != lock_bd_sha_actual:
        raise EmpaquetadoCopyleftError("Drift de requirements-build.lock: build_manifest != repo actual")

    redist = {_normalizar_pep503(p) for p in reconciliation_report.get("packages_summary", {}).get("redistributed", [])}
    faltantes = sorted(set(COMPONENTES_COPYLEFT_REQUERIDOS) - redist)
    if faltantes:
        raise EmpaquetadoCopyleftError(
            f"Componentes copyleft esperados ausentes en reconciliación efectiva: {faltantes}"
        )

    return {
        "commit_sha": commit,
        "tree_sha": tree,
        "exe_sha256": exe_sha,
        "exe_bytes": exe_bytes,
        "lock_runtime_sha256": lock_rt_sha_actual,
        "lock_build_sha256": lock_bd_sha_actual,
    }


def _resolver_version_app(repo_root: Path) -> str:
    init_py = repo_root / "sky_claw" / "__init__.py"
    if init_py.is_file():
        m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', init_py.read_text(encoding="utf-8"))
        if m:
            return m.group(1)
    raise EmpaquetadoCopyleftError("No se pudo resolver la versión real de sky-claw desde sky_claw/__init__.py")


def verificar_paquete_cumplimiento(
    zip_path: Path,
    *,
    expected_commit: str | None = None,
    expected_profile: str | None = None,
    expected_exe_sha256: str | None = None,
    required_components: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Verifica fail-closed un archivo ``compliance-sources.zip`` (B02-01 / B02-03)."""
    errores: list[str] = []
    errores.extend(validar_archivo_comprimido_seguro(zip_path))
    if errores:
        return {"technical_bundle_valid": False, "legal_certification": False, "errors": errores}

    with zipfile.ZipFile(zip_path, "r") as zf:
        nombres = [i.filename for i in zf.infolist() if not i.is_dir()]
        set_nombres = set(nombres)
        if "SHA256SUMS.txt" not in set_nombres:
            return {"technical_bundle_valid": False, "legal_certification": False, "errors": ["missing_sha256sums"]}
        if "compliance_manifest.json" not in set_nombres:
            return {
                "technical_bundle_valid": False,
                "legal_certification": False,
                "errors": ["missing_compliance_manifest"],
            }

        # 1. Validar SHA256SUMS.txt no circular y cobertura exacta (sin extras ni faltantes ni duplicados)
        raw_sums = zf.read("SHA256SUMS.txt").decode("utf-8", errors="replace").splitlines()
        sum_map: dict[str, str] = {}
        for linea in raw_sums:
            s = linea.strip()
            if not s:
                continue
            partes = s.split("  ", 1)
            if len(partes) != 2 or not _SHA256_RE.fullmatch(partes[0]):
                errores.append(f"invalid_sha256sums_line:{s[:80]}")
                continue
            h_exp, rel = partes[0], partes[1]
            if rel == "SHA256SUMS.txt":
                errores.append("circular_sha256sums_reference")
                continue
            if rel in sum_map:
                errores.append(f"duplicate_sha256sums_entry:{rel}")
                continue
            sum_map[rel] = h_exp

        if not sum_map:
            errores.append("empty_sha256sums")

        archivos_sin_sums = set_nombres - {"SHA256SUMS.txt"}
        for extra in sorted(archivos_sin_sums - set(sum_map)):
            errores.append(f"unlisted_file:{extra}")
        for falt in sorted(set(sum_map) - archivos_sin_sums):
            errores.append(f"missing_listed_file:{falt}")

        for rel, h_exp in sorted(sum_map.items()):
            if rel not in set_nombres:
                continue
            act = hashlib.sha256(zf.read(rel)).hexdigest()
            if act != h_exp:
                errores.append(f"sha256sums_mismatch:{rel}")

        # 2. Parseo estricto de compliance_manifest.json
        try:
            manifest = _cargar_json_estricto(zf.read("compliance_manifest.json"))
        except EmpaquetadoCopyleftError as exc:
            return {"technical_bundle_valid": False, "legal_certification": False, "errors": [*errores, str(exc)]}

        if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA_VERSION:
            errores.append("invalid_manifest_schema_version")
            return {"technical_bundle_valid": False, "legal_certification": False, "errors": errores}

        if manifest.get("legal_certification") is not False:
            errores.append("invalid_legal_certification_must_be_false")
        if not _es_int_estricto(manifest.get("exe_bytes")) or int(manifest["exe_bytes"]) <= 0:
            errores.append("invalid_exe_bytes")

        if expected_commit and manifest.get("commit_sha") != expected_commit:
            errores.append(f"commit_mismatch:{manifest.get('commit_sha')}!={expected_commit}")
        if expected_profile and manifest.get("profile") != expected_profile:
            errores.append(f"profile_mismatch:{manifest.get('profile')}!={expected_profile}")
        if expected_exe_sha256 and manifest.get("exe_sha256") != expected_exe_sha256:
            errores.append(f"exe_sha_mismatch:{manifest.get('exe_sha256')}!={expected_exe_sha256}")

        # Validar app_source
        app_rel = str(manifest.get("app_source_archive", ""))
        app_sha = str(manifest.get("app_source_sha256", ""))
        if app_rel not in set_nombres:
            errores.append(f"missing_app_source:{app_rel}")
        elif hashlib.sha256(zf.read(app_rel)).hexdigest() != app_sha:
            errores.append(f"app_source_sha256_mismatch:{app_rel}")

        # Validar componentes copyleft
        comps = manifest.get("components", [])
        if not isinstance(comps, list):
            errores.append("invalid_components_list")
            comps = []

        esperados = (
            set(required_components) if required_components is not None else set(COMPONENTES_COPYLEFT_REQUERIDOS)
        )
        vistos: set[str] = set()
        for c in comps:
            if not isinstance(c, dict):
                errores.append("invalid_component_entry")
                continue
            nombre = _normalizar_pep503(str(c.get("name", "")))
            ver = str(c.get("version", ""))
            vistos.add(nombre)

            src_url = str(c.get("upstream_source_ref", ""))
            if any(pat in src_url.lower() for pat in _PATRONES_URL_MUTABLE):
                errores.append(f"mutable_branch_ref:{nombre}:{src_url}")

            whl_name = str(c.get("wheel_filename", ""))
            if ver and f"-{ver}-" not in whl_name:
                errores.append(f"version_wheel_mismatch:{nombre}:{ver}:{whl_name}")
            if "win_amd64" not in whl_name and "py3-none-any" not in whl_name:
                errores.append(f"abi_platform_mismatch:{nombre}:{whl_name}")

            rel_src = str(c.get("bundle_source_path", ""))
            err_rel = _validar_nombre_miembro_archivo(rel_src)
            if err_rel or rel_src not in set_nombres:
                errores.append(f"missing_or_unsafe_source_archive:{nombre}:{rel_src}")
                continue
            sdist_sha_exp = str(c.get("sdist_sha256", ""))
            if not _SHA256_RE.fullmatch(sdist_sha_exp):
                errores.append(f"invalid_sdist_sha256:{nombre}")
                continue
            if hashlib.sha256(zf.read(rel_src)).hexdigest() != sdist_sha_exp:
                errores.append(f"source_sha256_mismatch:{nombre}")

        faltantes = sorted(esperados - vistos)
        if faltantes:
            errores.append(f"incomplete_component_list:{','.join(faltantes)}")

    return {
        "technical_bundle_valid": len(errores) == 0,
        "legal_certification": False,
        "public_distribution_satisfied": False,
        "zip_sha256": _sha256_archivo(zip_path)[0],
        "zip_bytes": zip_path.stat().st_size,
        "errors": errores,
    }


def empaquetar_paquete_cumplimiento(
    *,
    repo_root: Path,
    perfil: str,
    build_dir: Path,
    sources_dir: Path,
    out_dir: Path,
    app_version: str | None = None,
) -> dict[str, Any]:
    """Ensambla y verifica ``SkyClawApp-<ver>-<perfil>-compliance-sources.zip`` desde evidencias 03A/03B."""
    out_res = validar_ruta_destino_exclusiva(out_dir, repo_root, etiqueta="out_dir")
    _verificar_sin_reparse_en_cadena(build_dir, etiqueta="build_dir")
    _verificar_sin_reparse_en_cadena(sources_dir, etiqueta="sources_dir")

    # 1. Leer artefactos reales de 03A/03B
    bm_path = build_dir / "build_manifest.json"
    inv_path = build_dir / "inventory.json"
    rec_path = build_dir / "reconciliation_report.json"
    sbom_path = build_dir / "sbom.spdx.json"
    for req_f in (bm_path, inv_path, rec_path, sbom_path):
        if not req_f.is_file():
            raise EmpaquetadoCopyleftError(f"Artefacto 03A/03B requerido ausente: {req_f}")

    build_manifest = _cargar_json_estricto(bm_path.read_bytes())
    inventory = _cargar_json_estricto(inv_path.read_bytes())
    reconciliation = _cargar_json_estricto(rec_path.read_bytes())
    sbom = _cargar_json_estricto(sbom_path.read_bytes())

    identidad = validar_identidad_build(
        build_manifest, inventory, reconciliation, sbom, perfil=perfil, repo_root=repo_root
    )

    # 2. Censo copyleft contra PR-LIC-01 y ambos locks
    pr_lic_01_manifest = _cargar_json_estricto((repo_root / "licenses/third_party/manifest.json").read_bytes())
    censo = censar_componentes_copyleft(
        pr_lic_01_manifest,
        repo_root / "requirements.lock",
        repo_root / "requirements-native-parallax.lock",
    )
    if censo["errores"]:
        raise EmpaquetadoCopyleftError("Censo copyleft falló: " + "; ".join(censo["errores"]))

    lock_rt = parsear_lockfile(repo_root / _PERFIL_A_LOCK[perfil])
    version_app = app_version or _resolver_version_app(repo_root)
    commit_sha = identidad["commit_sha"]

    # 3. Staging exclusivo
    staging_parent = Path(tempfile.mkdtemp(prefix="skyclaw-copyleft-pack-"))
    staging = staging_parent / "bundle_tree"
    staging.mkdir()
    try:
        # 3a. Snapshot exacto del commit vía git archive (nunca copia worktree sucio ni .git)
        app_rel = f"app_source/sky_claw_{commit_sha[:12]}.zip"
        app_zip_path = staging / app_rel
        app_zip_path.parent.mkdir(parents=True, exist_ok=True)
        proc_git = subprocess.run(
            ["git", "-C", str(repo_root), "archive", "--format=zip", "-o", str(app_zip_path), commit_sha],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc_git.returncode != 0 or not app_zip_path.is_file():
            raise EmpaquetadoCopyleftError(f"git archive falló para {commit_sha}: {proc_git.stderr.strip()}")
        err_app_zip = validar_archivo_comprimido_seguro(app_zip_path)
        if err_app_zip:
            raise EmpaquetadoCopyleftError(f"app_source ZIP inseguro: {err_app_zip}")
        app_sha, _ = _sha256_archivo(app_zip_path)

        # 3b. Copiar y verificar los 9 sdists contra hashes del lock
        comp_entries: list[dict[str, Any]] = []
        for nombre, meta in sorted(COMPONENTES_COPYLEFT_REQUERIDOS.items()):
            ver = meta["version"]
            sdist_fn = f"{nombre}-{ver}.tar.gz"
            src_cand = sources_dir / sdist_fn
            if not src_cand.is_file():
                raise EmpaquetadoCopyleftError(f"Falta sdist verificado en sources_dir: {src_cand}")
            err_tar = validar_archivo_comprimido_seguro(src_cand)
            if err_tar:
                raise EmpaquetadoCopyleftError(f"sdist inseguro ({sdist_fn}): {err_tar}")
            sdist_sha, sdist_bytes = _sha256_archivo(src_cand)
            if sdist_sha not in lock_rt[nombre]["hashes"]:
                raise EmpaquetadoCopyleftError(
                    f"Hash de {sdist_fn} ({sdist_sha[:12]}) no figura entre los hashes autorizados en {_PERFIL_A_LOCK[perfil]}"
                )
            sub = "lgpl" if meta["grupo"] == "LGPL-2.1-or-later" else "mpl"
            rel_dst = f"sources/{sub}/{sdist_fn}"
            dst_p = staging / rel_dst
            dst_p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_cand, dst_p)

            whl_fn = (
                f"{nombre}-{ver}-py3-none-any.whl"
                if meta["es_pure_python"]
                else f"{nombre}-{ver}-cp311-cp311-win_amd64.whl"
            )
            comp_entries.append(
                {
                    "component_id": f"pypi:{nombre}@{ver}",
                    "name": nombre,
                    "version": ver,
                    "group": meta["grupo"],
                    "license_concluded": meta["licencia_concluida"],
                    "wheel_filename": whl_fn,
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
                    "legal_review_status": "PENDING_LEGAL_REVIEW",
                    "publication_blocker": "YES_UNTIL_PR_LIC_04_LEGAL_SIGN_OFF",
                }
            )

        # 3c. Copiar guía, script standalone de recombinación y textos legales PR-LIC-01
        shutil.copy2(
            repo_root / "docs/compliance/REBUILD_WITH_MODIFIED_LGPL.md", staging / "REBUILD_WITH_MODIFIED_LGPL.md"
        )
        shutil.copy2(repo_root / "scripts/recombinar_lgpl.py", staging / "recombinar_lgpl.py")
        lic_dst = staging / "licenses"
        lic_dst.mkdir(parents=True, exist_ok=True)
        shutil.copy2(repo_root / "THIRD_PARTY_NOTICES.md", lic_dst / "THIRD_PARTY_NOTICES.md")
        shutil.copy2(repo_root / "licenses/third_party/manifest.json", lic_dst / "pr_lic_01_manifest.json")
        texts_dst = lic_dst / "third_party_texts"
        shutil.copytree(repo_root / "licenses/third_party/texts", texts_dst)

        # 3d. Escribir compliance_manifest.json
        manifest_payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "created_utc": datetime.now(UTC).isoformat(),
            "commit_sha": commit_sha,
            "tree_sha": identidad["tree_sha"],
            "app_version": version_app,
            "profile": perfil,
            "exe_name": "SkyClawApp.exe",
            "exe_sha256": identidad["exe_sha256"],
            "exe_bytes": identidad["exe_bytes"],
            "technical_bundle_valid": True,
            "legal_certification": False,
            "public_distribution_satisfied": False,
            "hash_normalization": {
                "bundle_binary_files": "raw_bytes_sha256",
                "pr_lic_01_text_documents": "lf_canonical_sha256",
            },
            "build_evidence_sha256": {
                "build_manifest_json": _sha256_archivo(bm_path)[0],
                "inventory_json": _sha256_archivo(inv_path)[0],
                "reconciliation_report_json": _sha256_archivo(rec_path)[0],
                "sbom_spdx_json": _sha256_archivo(sbom_path)[0],
                "lock_runtime": identidad["lock_runtime_sha256"],
                "lock_build": identidad["lock_build_sha256"],
            },
            "app_source_archive": app_rel,
            "app_source_sha256": app_sha,
            "external_build_prerequisites": [
                "Python 3.11.9 (64-bit, cp311-win_amd64)",
                "Microsoft Visual C++ Build Tools + Windows 10/11 SDK (solo para recompilar extensiones nativas C: pybcj, inflate64, pyppmd)",
                "Acceso a PyPI o caché local verificada por SHA-256 para instalar ruedas no modificadas de requirements*.lock",
            ],
            "components": comp_entries,
            "duales_or_con_eleccion_candidata": censo["duales_or_con_eleccion_permisiva"],
            "excepciones_bootloader_build": censo["excepciones_bootloader_build"],
            "retained_legal_blockers": list(_BLOQUEOS_LEGALES_RETENIDOS),
        }
        (staging / "compliance_manifest.json").write_text(
            json.dumps(manifest_payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

        # 3e. Sellar SHA256SUMS.txt no circular
        sum_lines: list[str] = []
        for f in sorted(staging.rglob("*")):
            if f.is_file():
                rel = f.relative_to(staging).as_posix()
                sum_lines.append(f"{_sha256_archivo(f)[0]}  {rel}")
        (staging / "SHA256SUMS.txt").write_bytes(("\n".join(sum_lines) + "\n").encode("utf-8"))

        # 3f. Comprimir en staging y verificar antes de promover
        zip_name = f"SkyClawApp-{version_app}-{perfil}-compliance-sources.zip"
        staged_zip = staging_parent / zip_name
        with zipfile.ZipFile(staged_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for f in sorted(staging.rglob("*")):
                if f.is_file():
                    zf.write(f, f.relative_to(staging).as_posix())

        verif = verificar_paquete_cumplimiento(
            staged_zip,
            expected_commit=commit_sha,
            expected_profile=perfil,
            expected_exe_sha256=identidad["exe_sha256"],
        )
        if not verif["technical_bundle_valid"]:
            raise EmpaquetadoCopyleftError(f"Auto-verificación del paquete falló: {verif['errors']}")

        # 4. Promoción exclusiva a out_res
        os.mkdir(out_res)
        final_zip = out_res / zip_name
        shutil.copy2(staged_zip, final_zip)
        reporte_ext = {
            "schema_version": SCHEMA_VERSION,
            "bundle_zip": zip_name,
            "bundle_zip_sha256": verif["zip_sha256"],
            "bundle_zip_bytes": verif["zip_bytes"],
            "commit_sha": commit_sha,
            "profile": perfil,
            "exe_sha256": identidad["exe_sha256"],
            "technical_bundle_valid": True,
            "legal_certification": False,
            "public_distribution_satisfied": False,
            "verification": verif,
        }
        (out_res / "bundle_verification_report.json").write_text(
            json.dumps(reporte_ext, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return reporte_ext
    finally:
        shutil.rmtree(staging_parent, ignore_errors=True)


def _construir_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Empaquetador y verificador de fuentes copyleft LGPL/MPL (PR-LIC-02).")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pack = sub.add_parser("pack", help="Ensambla y verifica compliance-sources.zip para un perfil.")
    p_pack.add_argument("--profile", choices=sorted(_PERFIL_A_LOCK), required=True)
    p_pack.add_argument(
        "--build-dir", type=Path, required=True, help="Directorio de evidencias 03B (build_manifest.json, etc.)."
    )
    p_pack.add_argument("--sources-dir", type=Path, required=True, help="Directorio con los 9 sdists verificados.")
    p_pack.add_argument("--out-dir", type=Path, required=True, help="Directorio nuevo exclusivo de salida.")
    p_pack.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[1])
    p_pack.add_argument("--app-version", default=None)

    p_ver = sub.add_parser("verify", help="Verifica fail-closed un compliance-sources.zip.")
    p_ver.add_argument("bundle_zip", type=Path)
    p_ver.add_argument("--expected-commit", default=None)
    p_ver.add_argument("--expected-profile", choices=sorted(_PERFIL_A_LOCK), default=None)
    p_ver.add_argument("--expected-exe-sha256", default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _construir_parser().parse_args(argv)
    try:
        if args.cmd == "pack":
            res = empaquetar_paquete_cumplimiento(
                repo_root=args.repo_root,
                perfil=args.profile,
                build_dir=args.build_dir,
                sources_dir=args.sources_dir,
                out_dir=args.out_dir,
                app_version=args.app_version,
            )
            print(json.dumps(res, indent=2, sort_keys=True))
            return EXIT_OK
        res = verificar_paquete_cumplimiento(
            args.bundle_zip,
            expected_commit=args.expected_commit,
            expected_profile=args.expected_profile,
            expected_exe_sha256=args.expected_exe_sha256,
        )
        print(json.dumps(res, indent=2, sort_keys=True))
        return EXIT_OK if res["technical_bundle_valid"] else EXIT_FAIL_CLOSED
    except EmpaquetadoCopyleftError as exc:
        print(f"ERROR FAIL-CLOSED: {exc}", file=sys.stderr)
        return EXIT_FAIL_CLOSED
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR INESPERADO: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
