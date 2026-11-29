"""Suite TDD AAA para PR-LIC-02: empaquetador de fuentes copyleft, recombinador LGPL y anclas.

Cubre AT-01..AT-07, M1..M10 (incluidos M10a/b/c), seguridad de archivos ZIP/TAR/wheel (B02-03),
aislamiento de receptor limpio (B02-02) y preservación de avisos/bloqueos jurídicos (B02-05).
"""

from __future__ import annotations

import ast
import base64
import hashlib
import io
import json
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
WORK_MANIFEST = REPO_ROOT / "licenses" / "third_party" / "manifest.json"
WORK_NOTICES = REPO_ROOT / "THIRD_PARTY_NOTICES.md"
GUIDE_PATH = REPO_ROOT / "docs" / "compliance" / "REBUILD_WITH_MODIFIED_LGPL.md"
PACKER_PATH = REPO_ROOT / "scripts" / "empaquetar_fuentes_copyleft.py"
RECOMB_PATH = REPO_ROOT / "scripts" / "recombinar_lgpl.py"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _crear_tar_gz_simple(destino: Path, archivos: dict[str, bytes]) -> str:
    destino.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(destino, "w:gz") as tf:
        for nombre, contenido in archivos.items():
            info = tarfile.TarInfo(name=nombre)
            info.size = len(contenido)
            tf.addfile(info, io.BytesIO(contenido))
    return _sha256_bytes(destino.read_bytes())


def _crear_wheel_sintetica(
    destino: Path,
    *,
    pkg: str,
    version: str,
    tag: str,
    archivos_extra: dict[str, bytes] | None = None,
    corromper_record: bool = False,
) -> str:
    """Crea una wheel PEP 427 válida (con METADATA, WHEEL y RECORD con hashes SHA-256)."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    dist_info = f"{pkg.replace('-', '_')}-{version}.dist-info"
    metadata = f"Metadata-Version: 2.1\nName: {pkg}\nVersion: {version}\n".encode()
    purelib = "true" if tag.endswith("none-any") else "false"
    wheel_meta = f"Wheel-Version: 1.0\nGenerator: skyclaw-test\nRoot-Is-Purelib: {purelib}\nTag: {tag}\n".encode()

    archivos: dict[str, bytes] = {
        f"{dist_info}/METADATA": metadata,
        f"{dist_info}/WHEEL": wheel_meta,
    }
    if archivos_extra:
        archivos.update(archivos_extra)

    record_lines: list[str] = []
    with zipfile.ZipFile(destino, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, data in sorted(archivos.items()):
            zf.writestr(rel, data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
            if corromper_record and not rel.startswith(dist_info):
                digest = "A" * len(digest)
            record_lines.append(f"{rel},sha256={digest},{len(data)}")
        record_lines.append(f"{dist_info}/RECORD,,")
        zf.writestr(f"{dist_info}/RECORD", ("\n".join(record_lines) + "\n").encode("utf-8"))
    return _sha256_bytes(destino.read_bytes())


def _construir_paquete_sintetico_valido(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    """Crea un ZIP de paquete de cumplimiento válido para pruebas discriminantes y mutaciones."""
    from scripts.empaquetar_fuentes_copyleft import COMPONENTES_COPYLEFT_REQUERIDOS, SCHEMA_VERSION

    commit = "a" * 40
    exe_sha = "b" * 64
    staging = tmp_path / "staging_valid"
    staging.mkdir(parents=True)

    componentes_manifest: list[dict[str, Any]] = []
    for nombre, meta in sorted(COMPONENTES_COPYLEFT_REQUERIDOS.items()):
        sub = "lgpl" if meta["grupo"] == "LGPL-2.1-or-later" else "mpl"
        sdist_name = f"{nombre}-{meta['version']}.tar.gz"
        rel_src = f"sources/{sub}/{sdist_name}"
        src_path = staging / rel_src
        src_sha = _crear_tar_gz_simple(src_path, {f"{nombre}-{meta['version']}/LICENSE": b"License text"})
        whl_name = (
            f"{nombre}-{meta['version']}-py3-none-any.whl"
            if meta["es_pure_python"]
            else f"{nombre}-{meta['version']}-cp311-cp311-win_amd64.whl"
        )
        componentes_manifest.append(
            {
                "component_id": f"pypi:{nombre}@{meta['version']}",
                "name": nombre,
                "version": meta["version"],
                "group": meta["grupo"],
                "license_concluded": meta["licencia_concluida"],
                "wheel_filename": whl_name,
                "wheel_sha256": "c" * 64,
                "sdist_filename": sdist_name,
                "sdist_sha256": src_sha,
                "bundle_source_path": rel_src,
                "upstream_source_ref": f"https://files.pythonhosted.org/packages/immutable/{sdist_name}",
                "relink_required": meta["relink_requerido"],
                "local_modifications": False,
                "legal_review_status": "PENDING_LEGAL_REVIEW",
                "publication_blocker": "YES_UNTIL_PR_LIC_04_LEGAL_SIGN_OFF",
            }
        )

    app_zip = staging / "app_source" / f"sky_claw_{commit[:12]}.zip"
    app_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(app_zip, "w") as zf:
        zf.writestr("sky_claw.spec", "a = Analysis([])\n")
        zf.writestr("pyproject.toml", "[project]\nname='sky-claw'\n")
    app_sha = _sha256_bytes(app_zip.read_bytes())

    for rel, content in (
        ("REBUILD_WITH_MODIFIED_LGPL.md", b"# Rebuild\n"),
        ("recombinar_lgpl.py", b"print('ok')\n"),
        ("licenses/THIRD_PARTY_NOTICES.md", b"# Notices\n"),
    ):
        p = staging / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)

    manifest: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "commit_sha": commit,
        "tree_sha": "d" * 40,
        "app_version": "0.2.4",
        "profile": "base",
        "exe_name": "SkyClawApp.exe",
        "exe_sha256": exe_sha,
        "exe_bytes": 123456,
        "technical_bundle_valid": True,
        "legal_certification": False,
        "public_distribution_satisfied": False,
        "hash_normalization": {
            "bundle_binary_files": "raw_bytes_sha256",
            "pr_lic_01_text_documents": "lf_canonical_sha256",
        },
        "app_source_archive": f"app_source/sky_claw_{commit[:12]}.zip",
        "app_source_sha256": app_sha,
        "components": componentes_manifest,
        "retained_legal_blockers": [
            "B-LIC02-03:pending_legal_review",
            "PR-LIC-04:9_frontend_pending_documentary_evidence",
            "PR-LIC-04:mo2_pyqt6_boundary",
            "SEPARATE:auto_parallax_regla",
        ],
    }
    (staging / "compliance_manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    # Generar SHA256SUMS.txt no circular
    sum_lines = []
    for f in sorted(staging.rglob("*")):
        if f.is_file():
            rel = f.relative_to(staging).as_posix()
            sum_lines.append(f"{_sha256_bytes(f.read_bytes())}  {rel}")
    (staging / "SHA256SUMS.txt").write_bytes(("\n".join(sum_lines) + "\n").encode("utf-8"))

    bundle_zip = tmp_path / "SkyClawApp-0.2.4-base-compliance-sources.zip"
    with zipfile.ZipFile(bundle_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(staging.rglob("*")):
            if f.is_file():
                zf.write(f, f.relative_to(staging).as_posix())

    return bundle_zip, manifest


# ── AT-07: Ancla de enumeración copyleft (regla del hermano) ─────────────────


def test_at07_ancla_enumeracion_copyleft_contra_manifiesto_y_ambos_locks() -> None:
    """Detecta cualquier componente copyleft nuevo, cambio de versión o expresión en manifest y ambos locks."""
    from scripts.empaquetar_fuentes_copyleft import COMPONENTES_COPYLEFT_REQUERIDOS, censar_componentes_copyleft

    manifiesto = json.loads(WORK_MANIFEST.read_text(encoding="utf-8"))
    censo = censar_componentes_copyleft(
        manifiesto,
        REPO_ROOT / "requirements.lock",
        REPO_ROOT / "requirements-native-parallax.lock",
    )

    assert censo["errores"] == []
    assert set(censo["requeridos_en_paquete"]) == set(COMPONENTES_COPYLEFT_REQUERIDOS)
    assert set(censo["lgpl"]) == {"py7zr", "multivolumefile", "pybcj", "inflate64", "pyppmd"}
    assert set(censo["mpl"]) == {"bidict", "certifi", "grpcio", "orjson"}
    # Dual OR (DomPurify) y Bootloader Exception (PyInstaller) deben clasificarse aparte, sin falsos positivos
    assert "js:dompurify" in censo["duales_or_con_eleccion_permisiva"]
    assert "pypi:pyinstaller@6.22.3" in censo["excepciones_bootloader_build"]


def test_at07_detecta_nuevo_paquete_copyleft_no_cubierto() -> None:
    """Mutación de ancla: agregar un paquete LGPL/MPL nuevo en manifest.json debe fallar cerrado."""
    from scripts.empaquetar_fuentes_copyleft import censar_componentes_copyleft

    manifiesto = json.loads(WORK_MANIFEST.read_text(encoding="utf-8"))
    manifiesto["components"].append(
        {
            "component_id": "pypi:nuevo-copyleft@1.0.0",
            "name": "nuevo-copyleft",
            "type": "pypi_package",
            "version": "1.0.0",
            "license_declared": "LGPL-2.1-or-later",
            "license_concluded": "LGPL-2.1-or-later",
            "source_obligation": "YES_LGPL_2_1_SEC_6",
            "license_documents": [],
        }
    )
    censo = censar_componentes_copyleft(
        manifiesto,
        REPO_ROOT / "requirements.lock",
        REPO_ROOT / "requirements-native-parallax.lock",
    )
    assert any("nuevo-copyleft" in e for e in censo["errores"])


# ── AT-01 / AT-04 / P7 (M1..M7): Verificación de paquete y mutaciones ────────


def test_paquete_valido_pasa_y_separa_estado_tecnico_de_certificacion_legal(tmp_path: Path) -> None:
    """Un paquete íntegro pasa technical_bundle_valid=True pero conserva legal_certification=False."""
    from scripts.empaquetar_fuentes_copyleft import verificar_paquete_cumplimiento

    bundle_zip, manifest = _construir_paquete_sintetico_valido(tmp_path)
    res = verificar_paquete_cumplimiento(
        bundle_zip,
        expected_commit=manifest["commit_sha"],
        expected_profile="base",
        expected_exe_sha256=manifest["exe_sha256"],
    )
    assert res["technical_bundle_valid"] is True
    assert res["legal_certification"] is False
    assert res["errors"] == []


def test_m1_a_m6_mutaciones_paquete_son_matadas(tmp_path: Path) -> None:
    """M1 (fuente ausente), M2 (hash alterado), M3 (ABI), M4 (commit/EXE), M5 (incompleto), M6 (rama mutable)."""
    from scripts.empaquetar_fuentes_copyleft import verificar_paquete_cumplimiento

    bundle_zip, manifest = _construir_paquete_sintetico_valido(tmp_path)

    # M4: commit distinto y EXE distinto
    r_m4 = verificar_paquete_cumplimiento(
        bundle_zip, expected_commit="f" * 40, expected_exe_sha256=manifest["exe_sha256"]
    )
    assert r_m4["technical_bundle_valid"] is False
    assert any("commit_mismatch" in e for e in r_m4["errors"])

    r_m4_exe = verificar_paquete_cumplimiento(
        bundle_zip, expected_commit=manifest["commit_sha"], expected_exe_sha256="e" * 64
    )
    assert r_m4_exe["technical_bundle_valid"] is False
    assert any("exe_sha_mismatch" in e for e in r_m4_exe["errors"])

    # Helper para reempaquetar ZIP mutado
    def _mutar_zip(nombre: str, mutador) -> Path:
        dst = tmp_path / nombre
        with zipfile.ZipFile(bundle_zip, "r") as zin:
            items = {info.filename: zin.read(info.filename) for info in zin.infolist()}
        mutador(items)
        with zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for k, v in items.items():
                zout.writestr(k, v)
        return dst

    # M1: eliminar fuente LGPL
    z_m1 = _mutar_zip("m1.zip", lambda d: d.pop("sources/lgpl/py7zr-1.1.3.tar.gz"))
    assert verificar_paquete_cumplimiento(z_m1)["technical_bundle_valid"] is False

    # M2: alterar 1 byte de fuente MPL
    def _m2(d: dict[str, bytes]) -> None:
        raw = bytearray(d["sources/mpl/bidict-0.23.1.tar.gz"])
        raw[-1] ^= 0xFF
        d["sources/mpl/bidict-0.23.1.tar.gz"] = bytes(raw)

    z_m2 = _mutar_zip("m2.zip", _m2)
    assert verificar_paquete_cumplimiento(z_m2)["technical_bundle_valid"] is False

    # M3: ABI equivocado (manylinux/cp312)
    def _m3(d: dict[str, bytes]) -> None:
        m = json.loads(d["compliance_manifest.json"].decode("utf-8"))
        m["components"][0]["wheel_filename"] = "bidict-0.23.1-cp312-cp312-manylinux_x86_64.whl"
        d["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

    z_m3 = _mutar_zip("m3.zip", _m3)
    res_m3 = verificar_paquete_cumplimiento(z_m3)
    assert res_m3["technical_bundle_valid"] is False
    assert any("abi_platform_mismatch" in e for e in res_m3["errors"])

    # M5: lista incompleta (omitir orjson)
    def _m5(d: dict[str, bytes]) -> None:
        m = json.loads(d["compliance_manifest.json"].decode("utf-8"))
        m["components"] = [c for c in m["components"] if c["name"] != "orjson"]
        d["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

    z_m5 = _mutar_zip("m5.zip", _m5)
    res_m5 = verificar_paquete_cumplimiento(z_m5)
    assert res_m5["technical_bundle_valid"] is False
    assert any("incomplete_component_list" in e for e in res_m5["errors"])

    # M6: URL de rama mutable
    def _m6(d: dict[str, bytes]) -> None:
        m = json.loads(d["compliance_manifest.json"].decode("utf-8"))
        m["components"][0]["upstream_source_ref"] = "https://github.com/jab/bidict/tree/main"
        d["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

    z_m6 = _mutar_zip("m6.zip", _m6)
    res_m6 = verificar_paquete_cumplimiento(z_m6)
    assert res_m6["technical_bundle_valid"] is False
    assert any("mutable_branch_ref" in e for e in res_m6["errors"])


# ── B02-03 / M7: Seguridad de archivos ZIP/TAR/JSON ──────────────────────────


def test_m7_seguridad_zip_tar_rechaza_traversal_symlink_colision_y_claves_duplicadas(tmp_path: Path) -> None:
    """Rechaza traversal, nombres reservados Windows, colisiones de casing, symlinks en tar y JSON con claves duplicadas."""
    from scripts.empaquetar_fuentes_copyleft import (
        validar_archivo_comprimido_seguro,
        verificar_paquete_cumplimiento,
    )

    # ZIP con path traversal
    z_trav = tmp_path / "trav.zip"
    with zipfile.ZipFile(z_trav, "w") as zf:
        zf.writestr("../escape.txt", b"boom")
    assert validar_archivo_comprimido_seguro(z_trav) != []

    # ZIP con colisión case-insensitive Windows
    z_case = tmp_path / "case.zip"
    with zipfile.ZipFile(z_case, "w") as zf:
        zf.writestr("ReadMe.txt", b"a")
        zf.writestr("readme.txt", b"b")
    assert any("case_collision" in e for e in validar_archivo_comprimido_seguro(z_case))

    # ZIP con nombre reservado Windows
    z_res = tmp_path / "res.zip"
    with zipfile.ZipFile(z_res, "w") as zf:
        zf.writestr("dir/CON.txt", b"x")
    assert any("reserved_name" in e for e in validar_archivo_comprimido_seguro(z_res))

    # TAR con enlace simbólico
    t_sym = tmp_path / "sym.tar.gz"
    with tarfile.open(t_sym, "w:gz") as tf:
        ti = tarfile.TarInfo(name="pkg/link")
        ti.type = tarfile.SYMTYPE
        ti.linkname = "/etc/passwd"
        tf.addfile(ti)
    assert any("unsafe_link" in e for e in validar_archivo_comprimido_seguro(t_sym))

    # ZIP con archivo extra no cubierto en SHA256SUMS.txt
    bundle_zip, _ = _construir_paquete_sintetico_valido(tmp_path)
    z_extra = tmp_path / "extra.zip"
    with zipfile.ZipFile(bundle_zip, "r") as zin, zipfile.ZipFile(z_extra, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info.filename, zin.read(info.filename))
        zout.writestr("unlisted_extra.txt", b"sneaky")
    res_extra = verificar_paquete_cumplimiento(z_extra)
    assert res_extra["technical_bundle_valid"] is False
    assert any("unlisted_file" in e for e in res_extra["errors"])


# ── B02-02 / M10: Recombinador standalone, validación de wheels y composición 1..N ──


def test_b02_02_recombinar_lgpl_es_standalone_sin_imports_del_repo() -> None:
    """scripts/recombinar_lgpl.py debe ser ejecutable desde el paquete entregado sin importar sky_claw ni scripts."""
    arbol = ast.parse(RECOMB_PATH.read_text(encoding="utf-8"))
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Import):
            for alias in nodo.names:
                assert not alias.name.startswith(("sky_claw", "scripts")), f"Import prohibido: {alias.name}"
        elif isinstance(nodo, ast.ImportFrom) and nodo.module:
            assert not nodo.module.startswith(("sky_claw", "scripts")), f"ImportFrom prohibido: {nodo.module}"


def test_m10_validacion_wheel_modificada_rechaza_abi_no_lgpl_y_record_alterado(tmp_path: Path) -> None:
    """M10a (ABI cp312 en cp311), M10b (paquete no-LGPL), M10c (RECORD alterado / hash incorrecto)."""
    from scripts.recombinar_lgpl import RecombinacionError, inspeccionar_wheel_modificada

    # Wheel válida cp311-win_amd64 de pybcj
    w_ok = tmp_path / "pybcj-1.0.7-cp311-cp311-win_amd64.whl"
    sha_ok = _crear_wheel_sintetica(
        w_ok,
        pkg="pybcj",
        version="1.0.7",
        tag="cp311-cp311-win_amd64",
        archivos_extra={"bcj/_bcj.cp311-win_amd64.pyd": b"MZ_FAKE_PE"},
    )
    info = inspeccionar_wheel_modificada(w_ok, expected_sha256=sha_ok)
    assert info["name"] == "pybcj"
    assert info["version"] == "1.0.7"

    # M10a: ABI incompatible cp312
    w_abi = tmp_path / "pybcj-1.0.7-cp312-cp312-win_amd64.whl"
    _crear_wheel_sintetica(w_abi, pkg="pybcj", version="1.0.7", tag="cp312-cp312-win_amd64")
    with pytest.raises(RecombinacionError, match="ABI|Tag"):
        inspeccionar_wheel_modificada(w_abi)

    # Paquete fuera de las 5 LGPL autorizadas (p. ej. requests)
    w_nolgpl = tmp_path / "requests-2.32.0-py3-none-any.whl"
    _crear_wheel_sintetica(w_nolgpl, pkg="requests", version="2.32.0", tag="py3-none-any")
    with pytest.raises(RecombinacionError, match="autorizadas"):
        inspeccionar_wheel_modificada(w_nolgpl)

    # M10c: RECORD alterado dentro de la wheel
    w_bad_rec = tmp_path / "pybcj-1.0.7-cp311-cp311-win_amd64_bad.whl"
    _crear_wheel_sintetica(
        w_bad_rec,
        pkg="pybcj",
        version="1.0.7",
        tag="cp311-cp311-win_amd64",
        archivos_extra={"bcj/_bcj.cp311-win_amd64.pyd": b"MZ_FAKE_PE"},
        corromper_record=True,
    )
    with pytest.raises(RecombinacionError, match="RECORD"):
        inspeccionar_wheel_modificada(w_bad_rec)


# ── B02-05: Avisos, guía de receptor limpio y preservación de bloqueos ────────


def test_b02_05_avisos_y_guia_conservan_bloqueos_y_documentan_paquete() -> None:
    """THIRD_PARTY_NOTICES.md y REBUILD_WITH_MODIFIED_LGPL.md documentan A+D1 sin declarar certificación legal."""
    notices = WORK_NOTICES.read_text(encoding="utf-8")
    assert "compliance-sources.zip" in notices
    assert "REBUILD_WITH_MODIFIED_LGPL.md" in notices
    assert "RELEASE_PUBLICATION_HOLD" in notices or "PR-LIC-04" in notices
    assert "Apache-2.0 OR MPL-2.0" in notices
    assert "docs/LICENSES.txt" in notices
    assert "docs/license_notices.rst" in notices

    assert GUIDE_PATH.is_file()
    guide = GUIDE_PATH.read_text(encoding="utf-8")
    assert "SETUPTOOLS_SCM_PRETEND_VERSION" in guide
    assert "recombinar_lgpl.py" in guide
    assert "Visual Studio" in guide or "MSVC" in guide
    assert "FILTER_X86" in guide and "FILTER_BZIP2" in guide


# ── Endurecimiento adicional: JSON estricto, zip-bomb, identidad de build, M9 y 1..N ──


def test_b02_03_rechaza_claves_json_duplicadas_bool_como_tamano_y_zip_bomb(tmp_path: Path) -> None:
    """Rechaza JSON con claves duplicadas, bool como exe_bytes y archivos con ratio de compresión abusivo."""
    from scripts.empaquetar_fuentes_copyleft import (
        validar_archivo_comprimido_seguro,
        verificar_paquete_cumplimiento,
    )

    bundle_zip, _ = _construir_paquete_sintetico_valido(tmp_path)

    # Clave duplicada en compliance_manifest.json
    z_dup = tmp_path / "dup_json.zip"
    with zipfile.ZipFile(bundle_zip, "r") as zin, zipfile.ZipFile(z_dup, "w") as zout:
        for info in zin.infolist():
            if info.filename == "compliance_manifest.json":
                zout.writestr(info.filename, b'{"schema_version": 1, "schema_version": 1}')
            else:
                zout.writestr(info.filename, zin.read(info.filename))
    res_dup = verificar_paquete_cumplimiento(z_dup)
    assert res_dup["technical_bundle_valid"] is False
    assert any("Clave JSON duplicada" in e for e in res_dup["errors"])

    # Boolean disfrazado de entero en exe_bytes
    z_bool = tmp_path / "bool_size.zip"
    with zipfile.ZipFile(bundle_zip, "r") as zin, zipfile.ZipFile(z_bool, "w") as zout:
        for info in zin.infolist():
            if info.filename == "compliance_manifest.json":
                m = json.loads(zin.read(info.filename).decode("utf-8"))
                m["exe_bytes"] = True
                zout.writestr(info.filename, json.dumps(m).encode("utf-8"))
            else:
                zout.writestr(info.filename, zin.read(info.filename))
    res_bool = verificar_paquete_cumplimiento(z_bool)
    assert res_bool["technical_bundle_valid"] is False
    assert any("invalid_exe_bytes" in e for e in res_bool["errors"])

    # Zip-bomb sintética: 5 MiB de ceros comprimidos (>100x ratio)
    z_bomb = tmp_path / "bomb.zip"
    with zipfile.ZipFile(z_bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("zeros.bin", b"\x00" * (5 * 1024 * 1024))
    errs_bomb = validar_archivo_comprimido_seguro(z_bomb)
    assert any("zip_bomb_ratio" in e for e in errs_bomb)


def test_b02_01_validar_identidad_build_rechaza_build_no_certificable_y_mezcla_perfiles() -> None:
    """validar_identidad_build falla cerrado ante certifiable_controlled_build=False o mezcla de perfil/EXE/inventario."""
    from scripts.empaquetar_fuentes_copyleft import (
        COMPONENTES_COPYLEFT_REQUERIDOS,
        EmpaquetadoCopyleftError,
        _sha256_archivo,
        validar_identidad_build,
    )

    lock_rt_sha, _ = _sha256_archivo(REPO_ROOT / "requirements.lock")
    lock_bd_sha, _ = _sha256_archivo(REPO_ROOT / "requirements-build.lock")
    commit = "1" * 40
    exe_sha = "b" * 64

    def _fixtures(
        *, certifiable: bool = True, inv_exe_sha: str = exe_sha, profile: str = "base"
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
        bm = {
            "profile": profile,
            "git": {"commit": commit, "tree": "2" * 40, "source_tree_clean": True},
            "verdict": {"technical_build_valid": True, "certifiable_controlled_build": certifiable},
            "artifacts": {"exe": {"sha256": exe_sha, "bytes": 1024}},
            "lockfiles": {
                "runtime": {"sha256": lock_rt_sha},
                "build": {"sha256": lock_bd_sha},
            },
        }
        inv = {"exe": {"sha256": inv_exe_sha}}
        rec = {
            "exe": {"sha256": exe_sha},
            "packages_summary": {"redistributed": sorted(COMPONENTES_COPYLEFT_REQUERIDOS)},
        }
        sbom = {"spdxVersion": "SPDX-2.3"}
        return bm, inv, rec, sbom

    bm, inv, rec, sbom = _fixtures()
    ok = validar_identidad_build(bm, inv, rec, sbom, perfil="base", repo_root=REPO_ROOT)
    assert ok["commit_sha"] == commit

    # Build no certificable (p. ej. árbol sucio o sin esquema SPDX)
    bm, inv, rec, sbom = _fixtures(certifiable=False)
    with pytest.raises(EmpaquetadoCopyleftError, match="certifiable_controlled_build"):
        validar_identidad_build(bm, inv, rec, sbom, perfil="base", repo_root=REPO_ROOT)

    # Perfil mezclado
    bm, inv, rec, sbom = _fixtures(profile="native-parallax")
    with pytest.raises(EmpaquetadoCopyleftError, match="perfiles"):
        validar_identidad_build(bm, inv, rec, sbom, perfil="base", repo_root=REPO_ROOT)

    # Inventario de otro EXE
    bm, inv, rec, sbom = _fixtures(inv_exe_sha="9" * 64)
    with pytest.raises(EmpaquetadoCopyleftError, match="Mezcla de EXE"):
        validar_identidad_build(bm, inv, rec, sbom, perfil="base", repo_root=REPO_ROOT)


def test_m9_recombinador_rechaza_destino_preexistente_y_limpia_entorno_subproceso(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M9: destino preexistente falla cerrado preservando archivos ajenos; subprocesos corren con entorno limpio."""
    from scripts.recombinar_lgpl import (
        RecombinacionError,
        _entorno_subproceso_limpio,
        recombinar_desde_paquete,
    )

    bundle_zip, _ = _construir_paquete_sintetico_valido(tmp_path)
    out_existente = tmp_path / "destino_ya_existe"
    out_existente.mkdir()
    ajeno = out_existente / "archivo_del_usuario.txt"
    ajeno.write_text("no borrar", encoding="utf-8")

    with pytest.raises(RecombinacionError, match="ya existe"):
        recombinar_desde_paquete(
            bundle_zip=bundle_zip,
            work_dir=out_existente,
            wheels_modificados=[],
            allow_unmodified_rebuild=True,
        )
    assert ajeno.read_text(encoding="utf-8") == "no borrar"

    # Ruedas duplicadas del mismo paquete en composición 1..N deben fallar antes de construir nada
    w1 = tmp_path / "py7zr-1.1.3-py3-none-any.whl"
    w2 = tmp_path / "py7zr-1.1.3-py3-none-any-v2.whl"
    _crear_wheel_sintetica(w1, pkg="py7zr", version="1.1.3", tag="py3-none-any")
    _crear_wheel_sintetica(w2, pkg="py7zr", version="1.1.3", tag="py3-none-any")
    with pytest.raises(RecombinacionError, match="duplicada"):
        recombinar_desde_paquete(
            bundle_zip=bundle_zip,
            work_dir=tmp_path / "destino_nuevo_dup",
            wheels_modificados=[(w1, None), (w2, None)],
        )

    # Entorno de subproceso limpio sin PYTHONPATH ni PIP_*, con PYTHONNOUSERSITE=1
    monkeypatch.setenv("PYTHONPATH", "C:\\ruta_contaminada")
    monkeypatch.setenv("PIP_EXTRA_INDEX_URL", "https://evil.invalid/simple")
    monkeypatch.setenv("SETUPTOOLS_SCM_PRETEND_VERSION", "9.9.9")
    env_limpio = _entorno_subproceso_limpio(tmp_path / "venv")
    assert "PYTHONPATH" not in env_limpio
    assert "PIP_EXTRA_INDEX_URL" not in env_limpio
    assert "SETUPTOOLS_SCM_PRETEND_VERSION" not in env_limpio
    assert env_limpio["PYTHONNOUSERSITE"] == "1"

    env_con_version = _entorno_subproceso_limpio(
        tmp_path / "venv",
        extra={"SETUPTOOLS_SCM_PRETEND_VERSION": "0.2.4"},
    )
    assert env_con_version["SETUPTOOLS_SCM_PRETEND_VERSION"] == "0.2.4"
