"""Recombinador standalone LGPL-2.1 §6(a) para SkyClawApp.exe (PR-LIC-02).

Diseñado para ejecutarse directamente desde el paquete acompañante ``compliance-sources.zip``
sin ninguna dependencia del checkout del desarrollador (100% stdlib Python).

Reconstruye ``SkyClawApp.exe`` (``onefile``) desde las fuentes entregadas sustituyendo 1..N
bibliotecas LGPL autorizadas modificadas por el usuario (``py7zr``, ``multivolumefile``,
``pybcj``, ``inflate64``, ``pyppmd``), manteniendo el resto de dependencias fijadas con
``--require-hashes --no-deps --only-binary=:all:``.

Todo binario producido se etiqueta ``EXPERIMENTAL / USER_MODIFIED`` (no es build oficial 03B).
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import zipfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_FAIL_CLOSED = 1
EXIT_ERROR = 2

BIBLIOTECAS_LGPL_AUTORIZADAS: frozenset[str] = frozenset(
    {
        "py7zr",
        "multivolumefile",
        "pybcj",
        "inflate64",
        "pyppmd",
    }
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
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
_PERFIL_A_LOCK: dict[str, str] = {
    "base": "requirements.lock",
    "native-parallax": "requirements-native-parallax.lock",
}


class RecombinacionError(ValueError):
    """Error fail-closed durante la validación o recombinación LGPL."""


def _normalizar_pep503(nombre: str) -> str:
    return re.sub(r"[-_.]+", "-", nombre).lower()


def _sha256_archivo(ruta: Path) -> str:
    h = hashlib.sha256()
    with ruta.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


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
            raise RecombinacionError(f"Ruta de {etiqueta} contiene symlink/junction/reparse: {cand}")
        if cand == cand.parent:
            break


def _validar_nombre_miembro_zip(nombre: str, *, max_depth: int = 24) -> None:
    if not nombre or "\x00" in nombre or "\\" in nombre or ":" in nombre:
        raise RecombinacionError(f"Ruta interna insegura en ZIP: {nombre!r}")
    if nombre.startswith(("/", "~")):
        raise RecombinacionError(f"Ruta absoluta prohibida en ZIP: {nombre!r}")
    partes = [p for p in nombre.rstrip("/").split("/") if p != ""]
    if len(partes) > max_depth:
        raise RecombinacionError(f"Profundidad excesiva en ZIP: {nombre!r}")
    for p in partes:
        if p in (".", ".."):
            raise RecombinacionError(f"Path traversal en ZIP: {nombre!r}")
        if p.endswith((" ", ".")):
            raise RecombinacionError(f"Nombre de archivo inseguro en ZIP: {nombre!r}")
        if p.split(".", 1)[0].upper() in _NOMBRES_RESERVADOS_WIN:
            raise RecombinacionError(f"Nombre reservado Windows en ZIP: {nombre!r}")


def _extraer_zip_seguro(
    zip_path: Path,
    destino: Path,
    *,
    max_entries: int = 20_000,
    max_total_bytes: int = 512 * 1024 * 1024,
) -> None:
    """Extrae un ZIP validando cada entrada contra traversal, enlaces, colisiones y zip-bombs."""
    destino.mkdir(parents=True, exist_ok=True)
    dest_res = destino.resolve()
    vistos: set[str] = set()
    total_bytes = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if len(infos) > max_entries:
            raise RecombinacionError(f"Demasiadas entradas en ZIP ({len(infos)} > {max_entries})")
        for info in infos:
            _validar_nombre_miembro_zip(info.filename)
            modo_unix = (info.external_attr >> 16) & 0o170000
            if modo_unix == stat.S_IFLNK:
                raise RecombinacionError(f"Enlace simbólico prohibido en ZIP: {info.filename}")
            if info.is_dir():
                continue
            clave = info.filename.casefold()
            if clave in vistos:
                raise RecombinacionError(f"Colisión o duplicado en ZIP: {info.filename}")
            vistos.add(clave)
            total_bytes += info.file_size
            if total_bytes > max_total_bytes:
                raise RecombinacionError(f"Tamaño descomprimido excesivo en ZIP: {total_bytes}")
            target = (dest_res / Path(*info.filename.split("/"))).resolve()
            if dest_res not in target.parents:
                raise RecombinacionError(f"Escape fuera de destino al extraer: {info.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as out:
                while chunk := src.read(1024 * 1024):
                    out.write(chunk)


def _tag_compatible(tag: str, target_python_tag: str, target_platform: str) -> bool:
    partes = tag.strip().split("-")
    if len(partes) != 3:
        return False
    py_tag, abi_tag, plat_tag = partes
    py_ok = py_tag in (target_python_tag, "py3", "py2.py3") or target_python_tag in py_tag.split(".")
    abi_ok = abi_tag in (target_python_tag, "none", "abi3")
    plat_ok = plat_tag in (target_platform, "any")
    return py_ok and abi_ok and plat_ok


def inspeccionar_wheel_modificada(
    whl_path: Path,
    *,
    expected_sha256: str | None = None,
    target_python_tag: str = "cp311",
    target_platform: str = "win_amd64",
) -> dict[str, Any]:
    """Valida una wheel modificada por el usuario inspeccionando METADATA, WHEEL (Tags) y RECORD."""
    if not whl_path.is_file() or whl_path.suffix.lower() != ".whl":
        raise RecombinacionError(f"Archivo de wheel inexistente o extensión inválida: {whl_path}")
    _verificar_sin_reparse_en_cadena(whl_path, etiqueta="wheel")

    actual_sha = _sha256_archivo(whl_path)
    if expected_sha256 is not None:
        exp_low = expected_sha256.lower()
        if not _SHA256_RE.fullmatch(exp_low) or actual_sha != exp_low:
            raise RecombinacionError(
                f"Hash SHA-256 de wheel no coincide para {whl_path.name}: esperado={exp_low[:12]} actual={actual_sha[:12]}"
            )

    try:
        with zipfile.ZipFile(whl_path, "r") as zf:
            infos = zf.infolist()
            nombres = [i.filename for i in infos if not i.is_dir()]
            for n in nombres:
                _validar_nombre_miembro_zip(n)

            meta_files = [n for n in nombres if n.endswith(".dist-info/METADATA") and n.count("/") == 1]
            wheel_files = [n for n in nombres if n.endswith(".dist-info/WHEEL") and n.count("/") == 1]
            rec_files = [n for n in nombres if n.endswith(".dist-info/RECORD") and n.count("/") == 1]
            if len(meta_files) != 1 or len(wheel_files) != 1 or len(rec_files) != 1:
                raise RecombinacionError(f"Wheel sin METADATA/WHEEL/RECORD válidos: {whl_path.name}")

            # Parsear METADATA
            meta_txt = zf.read(meta_files[0]).decode("utf-8", errors="replace")
            pkg_name = ""
            pkg_ver = ""
            for linea in meta_txt.splitlines():
                if not linea.strip():
                    break
                if linea.lower().startswith("name:"):
                    pkg_name = _normalizar_pep503(linea.split(":", 1)[1].strip())
                elif linea.lower().startswith("version:"):
                    pkg_ver = linea.split(":", 1)[1].strip()
            if not pkg_name or not pkg_ver:
                raise RecombinacionError(f"METADATA incompleto en wheel: {whl_path.name}")
            if pkg_name not in BIBLIOTECAS_LGPL_AUTORIZADAS:
                raise RecombinacionError(
                    f"Paquete {pkg_name!r} fuera de las 5 bibliotecas LGPL autorizadas: {sorted(BIBLIOTECAS_LGPL_AUTORIZADAS)}"
                )

            # Parsear WHEEL Tags (no confiar solo en el nombre del archivo)
            wheel_txt = zf.read(wheel_files[0]).decode("utf-8", errors="replace")
            tags = [
                linea.split(":", 1)[1].strip() for linea in wheel_txt.splitlines() if linea.lower().startswith("tag:")
            ]
            if not tags or not any(_tag_compatible(t, target_python_tag, target_platform) for t in tags):
                raise RecombinacionError(
                    f"ABI/Tag incompatible en WHEEL ({tags}) para {target_python_tag}-{target_platform}: {whl_path.name}"
                )

            # Verificar RECORD SHA-256 de todos los archivos internos
            rec_txt = zf.read(rec_files[0]).decode("utf-8", errors="replace")
            record_hashes: dict[str, str] = {}
            for row in csv.reader(io.StringIO(rec_txt)):
                if not row or not row[0].strip():
                    continue
                rel_member = row[0].strip()
                if rel_member == rec_files[0]:
                    continue
                if rel_member not in nombres:
                    raise RecombinacionError(f"Entrada de RECORD ausente en wheel: {rel_member}")
                hash_col = row[1].strip() if len(row) > 1 else ""
                if not hash_col.startswith("sha256="):
                    raise RecombinacionError(f"RECORD sin sha256= para {rel_member} en {whl_path.name}")
                b64_val = hash_col.split("=", 1)[1]
                pad = "=" * (-len(b64_val) % 4)
                try:
                    exp_hex = base64.urlsafe_b64decode(b64_val + pad).hex()
                except ValueError as exc:
                    raise RecombinacionError(f"RECORD sha256 malformado para {rel_member}") from exc
                act_hex = hashlib.sha256(zf.read(rel_member)).hexdigest()
                if act_hex != exp_hex:
                    raise RecombinacionError(f"Integridad RECORD falló para {rel_member} en {whl_path.name}")
                record_hashes[rel_member] = act_hex
    except zipfile.BadZipFile as exc:
        raise RecombinacionError(f"Wheel corrupta (ZIP inválido): {whl_path.name}: {exc}") from exc

    return {
        "name": pkg_name,
        "version": pkg_ver,
        "tags": tags,
        "wheel_path": str(whl_path.resolve()),
        "wheel_sha256": actual_sha,
        "record_hashes": record_hashes,
    }


def _entorno_subproceso_limpio(venv_dir: Path, *, extra: dict[str, str] | None = None) -> dict[str, str]:
    prohibidas = {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV"}
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("PIP_", "SETUPTOOLS_SCM_PRETEND_VERSION")) and k.upper() not in prohibidas
    }
    scripts_dir = venv_dir / ("Scripts" if os.name == "nt" else "bin")
    env["VIRTUAL_ENV"] = str(venv_dir)
    env["PATH"] = str(scripts_dir) + os.pathsep + env.get("PATH", "")
    env["PYTHONNOUSERSITE"] = "1"
    env["PIP_CONFIG_FILE"] = os.devnull
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PIP_NO_INPUT"] = "1"
    env["PIP_NO_CACHE_DIR"] = "1"
    if extra:
        env.update(extra)
    return env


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
        detalle = (proc.stderr or proc.stdout or "").strip()[-1500:]
        raise RecombinacionError(f"Falló paso '{etiqueta}' (rc={proc.returncode}): {detalle}")
    return proc


def _verificar_sha256sums_extraido(bundle_dir: Path) -> None:
    sums_p = bundle_dir / "SHA256SUMS.txt"
    if not sums_p.is_file():
        raise RecombinacionError("Falta SHA256SUMS.txt en el paquete extraído")
    for linea in sums_p.read_text(encoding="utf-8").splitlines():
        s = linea.strip()
        if not s:
            continue
        h_exp, rel = s.split("  ", 1)
        cand = bundle_dir / Path(*rel.split("/"))
        if not cand.is_file() or _sha256_archivo(cand) != h_exp:
            raise RecombinacionError(f"Verificación SHA256SUMS falló en receptor para {rel}")


def recombinar_desde_paquete(
    *,
    bundle_zip: Path,
    work_dir: Path,
    wheels_modificados: Sequence[tuple[Path, str | None]],
    python_exe: Path | None = None,
    allow_unmodified_rebuild: bool = False,
    timeout_s: int = 600,
) -> dict[str, Any]:
    """Reconstruye ``SkyClawApp.exe`` (``onefile``) en un entorno aislado desde ``compliance-sources.zip``."""
    if not wheels_modificados and not allow_unmodified_rebuild:
        raise RecombinacionError(
            "Debe indicar al menos una --wheel LGPL modificada o especificar --allow-unmodified-rebuild"
        )
    if not bundle_zip.is_file():
        raise RecombinacionError(f"Paquete de cumplimiento inexistente: {bundle_zip}")

    _verificar_sin_reparse_en_cadena(bundle_zip, etiqueta="bundle_zip")
    _verificar_sin_reparse_en_cadena(work_dir, etiqueta="work_dir")
    work_res = work_dir.resolve()
    if work_res.exists():
        raise RecombinacionError(f"work_dir ya existe (se exige directorio nuevo exclusivo): {work_res}")
    if {p.casefold() for p in work_res.parts} & _SEGMENTOS_PROHIBIDOS:
        raise RecombinacionError(f"work_dir contiene segmentos prohibidos: {work_res}")

    # Validar todas las wheels modificadas (1..N) antes de tocar el disco
    wheels_validadas: list[dict[str, Any]] = []
    pkgs_vistos: set[str] = set()
    for w_path, w_sha in wheels_modificados:
        info = inspeccionar_wheel_modificada(w_path, expected_sha256=w_sha)
        if info["name"] in pkgs_vistos:
            raise RecombinacionError(f"Biblioteca LGPL duplicada en --wheel: {info['name']}")
        pkgs_vistos.add(info["name"])
        wheels_validadas.append(info)

    os.mkdir(work_res)
    bundle_dir = work_res / "bundle"
    app_dir = work_res / "app"
    venv_dir = work_res / "venv"
    dist_dir = work_res / "dist"
    pyi_work = work_res / "pyi_work"
    exp_dir = work_res / "exported_licenses"

    _extraer_zip_seguro(bundle_zip, bundle_dir)
    _verificar_sha256sums_extraido(bundle_dir)

    manifest = json.loads((bundle_dir / "compliance_manifest.json").read_text(encoding="utf-8"))
    perfil = str(manifest["profile"])
    app_version = str(manifest["app_version"])
    if perfil not in _PERFIL_A_LOCK:
        raise RecombinacionError(f"Perfil no soportado en manifest: {perfil!r}")

    app_zip = bundle_dir / Path(*str(manifest["app_source_archive"]).split("/"))
    if _sha256_archivo(app_zip) != str(manifest["app_source_sha256"]):
        raise RecombinacionError("Hash de app_source_archive no coincide con compliance_manifest.json")
    _extraer_zip_seguro(app_zip, app_dir)

    py_base = (
        python_exe
        if python_exe is not None
        else (Path(sys.base_prefix) / ("python.exe" if os.name == "nt" else "python"))
    )
    _ejecutar(
        [str(py_base), "-m", "venv", str(venv_dir)],
        cwd=work_res,
        env=_entorno_subproceso_limpio(venv_dir),
        etiqueta="crear_venv",
    )
    py_venv = venv_dir / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")
    env_venv = _entorno_subproceso_limpio(venv_dir)

    # Instalar locks exactos con --require-hashes --no-deps --only-binary=:all:
    _ejecutar(
        [
            str(py_venv),
            "-m",
            "pip",
            "install",
            "--quiet",
            "--require-hashes",
            "--no-deps",
            "--only-binary=:all:",
            "-r",
            str(app_dir / "requirements-build.lock"),
        ],
        cwd=app_dir,
        env=env_venv,
        etiqueta="pip_install_build_lock",
        timeout_s=timeout_s,
    )
    _ejecutar(
        [
            str(py_venv),
            "-m",
            "pip",
            "install",
            "--quiet",
            "--require-hashes",
            "--no-deps",
            "--only-binary=:all:",
            "-r",
            str(app_dir / _PERFIL_A_LOCK[perfil]),
        ],
        cwd=app_dir,
        env=env_venv,
        etiqueta="pip_install_runtime_lock",
        timeout_s=timeout_s,
    )

    # Instalar sky-claw con SETUPTOOLS_SCM_PRETEND_VERSION acotada SOLO a este subproceso
    env_sc = _entorno_subproceso_limpio(venv_dir, extra={"SETUPTOOLS_SCM_PRETEND_VERSION": app_version})
    _ejecutar(
        [str(py_venv), "-m", "pip", "install", "--quiet", "--no-deps", "--no-build-isolation", "-e", "."],
        cwd=app_dir,
        env=env_sc,
        etiqueta="pip_install_skyclaw",
        timeout_s=timeout_s,
    )

    # Sustituir SOLO las 1..N wheels LGPL modificadas sin índice remoto (impide fallback a PyPI)
    site_packages = venv_dir / (
        "Lib/site-packages"
        if os.name == "nt"
        else f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
    )
    for winfo in wheels_validadas:
        _ejecutar(
            [str(py_venv), "-m", "pip", "install", "--no-deps", "--force-reinstall", "--no-index", winfo["wheel_path"]],
            cwd=work_res,
            env=env_venv,
            etiqueta=f"override_{winfo['name']}",
            timeout_s=timeout_s,
        )
        # Verificar anti-fallback: todos los archivos no-dist-info de la wheel están instalados con el hash exacto
        for rel_member, exp_hex in winfo["record_hashes"].items():
            if ".dist-info/" in rel_member:
                continue
            inst_file = site_packages / Path(*rel_member.split("/"))
            if not inst_file.is_file() or _sha256_archivo(inst_file) != exp_hex:
                raise RecombinacionError(
                    f"Verificación anti-fallback falló para {winfo['name']} ({rel_member}): no coincide con la wheel modificada"
                )

    _ejecutar([str(py_venv), "-m", "pip", "check"], cwd=app_dir, env=env_venv, etiqueta="pip_check")

    # Reconstruir SkyClawApp.exe onefile
    _ejecutar(
        [
            str(py_venv),
            "-m",
            "PyInstaller",
            str(app_dir / "sky_claw.spec"),
            "--clean",
            "--noconfirm",
            "--distpath",
            str(dist_dir),
            "--workpath",
            str(pyi_work),
        ],
        cwd=app_dir,
        env=env_venv,
        etiqueta="pyinstaller_recombined_onefile",
        timeout_s=timeout_s,
    )
    exe_out = dist_dir / ("SkyClawApp.exe" if os.name == "nt" else "SkyClawApp")
    if not exe_out.is_file():
        raise RecombinacionError(f"PyInstaller no produjo el ejecutable esperado: {exe_out}")

    # Smoke + --export-licenses sobre el EXE recombinado
    _ejecutar(
        [str(py_venv), str(app_dir / "scripts/smoke_frozen_executable.py"), str(exe_out)],
        cwd=app_dir,
        env=env_venv,
        etiqueta="smoke_recombined_exe",
    )
    _ejecutar(
        [str(exe_out), "--export-licenses", str(exp_dir)],
        cwd=work_res,
        env=env_venv,
        etiqueta="export_licenses_recombined_exe",
    )

    etiqueta_build = "EXPERIMENTAL_USER_MODIFIED" if wheels_validadas else "EXPERIMENTAL_UNMODIFIED_REBUILD"
    reporte: dict[str, Any] = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "build_label": etiqueta_build,
        "certifiable_official_build": False,
        "legal_certification": False,
        "bundle_zip_sha256": _sha256_archivo(bundle_zip),
        "commit_sha": manifest["commit_sha"],
        "profile": perfil,
        "app_version": app_version,
        "recombined_exe_path": str(exe_out),
        "recombined_exe_sha256": _sha256_archivo(exe_out),
        "recombined_exe_bytes": exe_out.stat().st_size,
        "baseline_exe_sha256": manifest["exe_sha256"],
        "smoke_passed": True,
        "export_licenses_files": sum(1 for f in exp_dir.rglob("*") if f.is_file()),
        "overridden_lgpl_wheels": [
            {"name": w["name"], "version": w["version"], "wheel_sha256": w["wheel_sha256"], "tags": w["tags"]}
            for w in wheels_validadas
        ],
    }
    (work_res / "recombination_report.json").write_text(
        json.dumps(reporte, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return reporte


def _parsear_arg_wheel(raw: str) -> tuple[Path, str | None]:
    if "=" in raw:
        ruta_str, sha_str = raw.rsplit("=", 1)
        return Path(ruta_str), sha_str.strip()
    return Path(raw), None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Recombinador standalone LGPL-2.1 §6(a) para SkyClawApp.exe.")
    parser.add_argument("--bundle", type=Path, required=True, help="Ruta a SkyClawApp-*-compliance-sources.zip")
    parser.add_argument("--work-dir", type=Path, required=True, help="Directorio nuevo exclusivo de trabajo")
    parser.add_argument(
        "--wheel",
        action="append",
        default=[],
        help="Ruta a wheel LGPL modificada (opcionalmente RUTA=SHA256). Repetible para 1..N sustituciones.",
    )
    parser.add_argument(
        "--allow-unmodified-rebuild", action="store_true", help="Permite reconstruir sin sustituciones LGPL"
    )
    parser.add_argument("--python", type=Path, default=None, help="Intérprete Python 3.11.9 x64 base")
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args(argv)

    try:
        wheels = [_parsear_arg_wheel(item) for item in args.wheel]
        res = recombinar_desde_paquete(
            bundle_zip=args.bundle,
            work_dir=args.work_dir,
            wheels_modificados=wheels,
            python_exe=args.python,
            allow_unmodified_rebuild=args.allow_unmodified_rebuild,
            timeout_s=args.timeout,
        )
        print(json.dumps(res, indent=2, sort_keys=True))
        return EXIT_OK
    except RecombinacionError as exc:
        print(f"ERROR FAIL-CLOSED: {exc}", file=sys.stderr)
        return EXIT_FAIL_CLOSED
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR INESPERADO: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
