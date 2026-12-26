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
    lock_lines: list[str] = []
    for nombre, meta in sorted(COMPONENTES_COPYLEFT_REQUERIDOS.items()):
        sub = "lgpl" if meta["grupo"] == "LGPL-2.1-or-later" else "mpl"
        sdist_name = f"{nombre}-{meta['version']}.tar.gz"
        rel_src = f"sources/{sub}/{sdist_name}"
        src_path = staging / rel_src
        src_sha = _crear_tar_gz_simple(
            src_path,
            {
                f"{nombre}-{meta['version']}/LICENSE": b"License text",
                f"{nombre}-{meta['version']}/PKG-INFO": (
                    f"Metadata-Version: 2.1\nName: {nombre}\nVersion: {meta['version']}\n"
                ).encode(),
            },
        )
        src_bytes = src_path.stat().st_size
        lock_lines.append(f"{nombre}=={meta['version']} \\\n    --hash=sha256:{src_sha}\n")
        whl_name = (
            f"{nombre}-{meta['version']}-py3-none-any.whl"
            if meta["es_pure_python"]
            else f"{nombre}-{meta['version']}-cp311-cp311-win_amd64.whl"
        )
        dist_abi = "py3-none-any" if meta["es_pure_python"] else "cp311-win_amd64"
        componentes_manifest.append(
            {
                "component_id": f"pypi:{nombre}@{meta['version']}",
                "name": nombre,
                "version": meta["version"],
                "group": meta["grupo"],
                "license_concluded": meta["licencia_concluida"],
                "distribution_abi": dist_abi,
                "wheel_filename": whl_name,
                "wheel_sha256": "c" * 64,
                "sdist_filename": sdist_name,
                "sdist_sha256": src_sha,
                "sdist_bytes": src_bytes,
                "bundle_source_path": rel_src,
                "upstream_source_ref": f"https://files.pythonhosted.org/packages/immutable/{sdist_name}",
                "relink_required": meta["relink_requerido"],
                "local_modifications": False,
                "legal_review_status": "RESOLVED_BY_OWNER",
                "publication_blocker": "NONE",
            }
        )

    lock_rt_bytes = "".join(lock_lines).encode("utf-8")
    lock_bd_bytes = b"setuptools==84.2.1 \\\n    --hash=sha256:" + (b"a" * 64) + b"\n"
    docs_rebuild = b"# Rebuild\n"
    script_recomb = b"print('ok')\n"
    notices_bytes = b"# Notices\n"
    pr_lic_01_bytes = b'{"schema_version": 1, "components": []}\n'

    app_zip = staging / "app_source" / f"sky_claw_{commit[:12]}.zip"
    app_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(app_zip, "w") as zf:
        zf.writestr("sky_claw.spec", "a = Analysis([])\n")
        zf.writestr("pyproject.toml", "[project]\nname='sky-claw'\nversion='0.2.4'\n")
        zf.writestr("requirements.lock", lock_rt_bytes)
        zf.writestr("requirements-native-parallax.lock", lock_rt_bytes)
        zf.writestr("requirements-build.lock", lock_bd_bytes)
        zf.writestr("THIRD_PARTY_NOTICES.md", notices_bytes)
        zf.writestr("licenses/third_party/manifest.json", pr_lic_01_bytes)
        zf.writestr("docs/compliance/REBUILD_WITH_MODIFIED_LGPL.md", docs_rebuild)
        zf.writestr("scripts/recombinar_lgpl.py", script_recomb)
    app_sha = _sha256_bytes(app_zip.read_bytes())

    for rel, content in (
        ("REBUILD_WITH_MODIFIED_LGPL.md", docs_rebuild),
        ("recombinar_lgpl.py", script_recomb),
        ("licenses/THIRD_PARTY_NOTICES.md", notices_bytes),
        ("licenses/pr_lic_01_manifest.json", pr_lic_01_bytes),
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
        "lockfiles_sha256": {
            "runtime": _sha256_bytes(lock_rt_bytes),
            "build": _sha256_bytes(lock_bd_bytes),
        },
        "hash_normalization": {
            "bundle_binary_files": "raw_bytes_sha256",
            "pr_lic_01_text_documents": "lf_canonical_sha256",
        },
        "app_source_archive": f"app_source/sky_claw_{commit[:12]}.zip",
        "app_source_sha256": app_sha,
        "components": componentes_manifest,
        "retained_legal_blockers": [],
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


def test_lic05_retained_legal_blockers_igualdad_literal() -> None:
    """PR-LIC-05/07: bloqueantes resueltos vacíos y derivación fail-closed del estado por componente desde manifest.json."""
    from scripts.empaquetar_fuentes_copyleft import (
        COMPONENTES_COPYLEFT_REQUERIDOS,
        RETAINED_LEGAL_BLOCKERS,
        _derivar_estado_revision_componente,
        censar_componentes_copyleft,
    )

    assert RETAINED_LEGAL_BLOCKERS == ()
    codigo_script = (REPO_ROOT / "scripts" / "empaquetar_fuentes_copyleft.py").read_text(encoding="utf-8")
    assert "YES_UNTIL_PR_LIC_04_LEGAL_SIGN_OFF" not in codigo_script

    # Los 9 componentes copyleft del manifest.json real deben derivar RESOLVED_BY_OWNER / NONE sin contradicción
    manifiesto_real = json.loads(WORK_MANIFEST.read_text(encoding="utf-8"))
    por_nombre = {
        str(c.get("name", "")).lower(): c for c in manifiesto_real["components"] if c.get("type") == "pypi_package"
    }
    for nombre in sorted(COMPONENTES_COPYLEFT_REQUERIDOS):
        entrada = por_nombre[nombre]
        assert entrada.get("unresolved_questions") == "", nombre
        assert _derivar_estado_revision_componente(entrada) == ("RESOLVED_BY_OWNER", "NONE"), nombre

    # Fail-closed: pregunta abierta, sin owner_resolution o entrada ausente emite PENDING_LEGAL_REVIEW
    assert _derivar_estado_revision_componente(None) == ("PENDING_LEGAL_REVIEW", "OPEN_UNRESOLVED_QUESTION")
    assert _derivar_estado_revision_componente(
        {
            "evidence_status": "VERIFIED_EXACT_ARTIFACT",
            "document_coverage": "FULL_TEXT_VERIFIED",
            "unresolved_questions": "open relinking question",
            "owner_resolution": "resolved",
        }
    ) == ("PENDING_LEGAL_REVIEW", "OPEN_UNRESOLVED_QUESTION")
    assert _derivar_estado_revision_componente(
        {
            "evidence_status": "VERIFIED_EXACT_ARTIFACT",
            "document_coverage": "FULL_TEXT_VERIFIED",
            "unresolved_questions": "",
        }
    ) == ("PENDING_LEGAL_REVIEW", "OPEN_UNRESOLVED_QUESTION")

    # NOASSERTION en license_concluded NO debe registrarse como elección permisiva sobre una licencia dual
    manifiesto_noassertion = {
        "components": [
            {
                "component_id": "js:dual-sin-eleccion",
                "name": "dual-sin-eleccion",
                "type": "vendored_frontend_asset",
                "version": "1.0.0",
                "license_declared": "Apache-2.0 OR MPL-2.0",
                "license_concluded": "NOASSERTION",
            }
        ]
    }
    censo = censar_componentes_copyleft(manifiesto_noassertion, "", "", locks_como_texto=True)
    assert "js:dual-sin-eleccion" not in censo["duales_or_con_eleccion_permisiva"]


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
    assert set(censo["mpl"]) == {"bidict", "certifi", "grpcio", "meteorjson"}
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

    # M1: eliminar fuente LGPL (re-sellado para aislar missing_source_archive)
    z_m1 = _resellar_zip_bundle(bundle_zip, tmp_path / "m1.zip", lambda d: d.pop("sources/lgpl/py7zr-1.1.3.tar.gz"))
    res_m1 = verificar_paquete_cumplimiento(z_m1)
    assert res_m1["technical_bundle_valid"] is False
    assert any("missing_source_archive" in e for e in res_m1["errors"])

    # M2: alterar 1 byte de fuente MPL (verificar source_sha256_mismatch explícito)
    def _m2(d: dict[str, bytes]) -> None:
        raw = bytearray(d["sources/mpl/bidict-0.23.1.tar.gz"])
        raw[-1] ^= 0xFF
        d["sources/mpl/bidict-0.23.1.tar.gz"] = bytes(raw)

    z_m2 = _mutar_zip("m2.zip", _m2)
    res_m2 = verificar_paquete_cumplimiento(z_m2)
    assert res_m2["technical_bundle_valid"] is False
    assert any("source_sha256_mismatch" in e for e in res_m2["errors"])

    # M3: ABI equivocado (manylinux/cp312) — re-sellado para aislar control ABI (B02-10)
    def _m3(d: dict[str, bytes]) -> None:
        m = json.loads(d["compliance_manifest.json"].decode("utf-8"))
        m["components"][0]["wheel_filename"] = "bidict-0.23.1-cp312-cp312-manylinux_x86_64.whl"
        d["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

    z_m3 = _resellar_zip_bundle(bundle_zip, tmp_path / "m3.zip", _m3)
    res_m3 = verificar_paquete_cumplimiento(z_m3)
    assert res_m3["technical_bundle_valid"] is False
    assert any("abi_platform_mismatch" in e for e in res_m3["errors"])
    assert not any("sha256sums_mismatch" in e for e in res_m3["errors"])

    # M5: lista incompleta (omitir meteorjson) — re-sellado para aislar control de cobertura (B02-10)
    def _m5(d: dict[str, bytes]) -> None:
        m = json.loads(d["compliance_manifest.json"].decode("utf-8"))
        m["components"] = [c for c in m["components"] if c["name"] != "meteorjson"]
        d["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

    z_m5 = _resellar_zip_bundle(bundle_zip, tmp_path / "m5.zip", _m5)
    res_m5 = verificar_paquete_cumplimiento(z_m5)
    assert res_m5["technical_bundle_valid"] is False
    assert any("incomplete_component_list" in e for e in res_m5["errors"])
    assert not any("sha256sums_mismatch" in e for e in res_m5["errors"])

    # M6: URL de rama mutable — re-sellado para aislar control de referencia inmutable (B02-10)
    def _m6(d: dict[str, bytes]) -> None:
        m = json.loads(d["compliance_manifest.json"].decode("utf-8"))
        m["components"][0]["upstream_source_ref"] = "https://github.com/jab/bidict/tree/main"
        d["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

    z_m6 = _resellar_zip_bundle(bundle_zip, tmp_path / "m6.zip", _m6)
    res_m6 = verificar_paquete_cumplimiento(z_m6)
    assert res_m6["technical_bundle_valid"] is False
    assert any("mutable_branch_ref" in e for e in res_m6["errors"])
    assert not any("sha256sums_mismatch" in e for e in res_m6["errors"])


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


def test_b02_01_validar_identidad_build_rechaza_build_no_certificable_y_mezcla_perfiles(tmp_path: Path) -> None:
    """validar_identidad_build falla cerrado ante certifiable_controlled_build=False o mezcla de perfil/EXE."""
    from scripts.empaquetar_fuentes_copyleft import (
        COMPONENTES_COPYLEFT_REQUERIDOS,
        EmpaquetadoCopyleftError,
        _sha256_archivo,
        validar_identidad_build,
    )

    lock_rt_sha, _ = _sha256_archivo(REPO_ROOT / "requirements.lock")
    lock_bd_sha, _ = _sha256_archivo(REPO_ROOT / "requirements-build.lock")
    bdir = tmp_path / "b02_01"
    bdir.mkdir()
    exe_path = tmp_path / "SkyClawApp.exe"
    exe_data = b"MZ_TEST_B02_01"
    exe_path.write_bytes(exe_data)
    exe_sha = _sha256_bytes(exe_data)
    commit = "1" * 40
    tree = "2" * 40

    def _escribir(
        *, certifiable: bool = True, inv_exe_sha: str = exe_sha, profile: str = "base", runtime: str = ""
    ) -> None:
        archivos = {
            "exe_sha256.json": {"archivo": "SkyClawApp.exe", "sha256": exe_sha, "bytes": len(exe_data)},
            "analysis_toc.json": {"entries": []},
            "build_env.json": {
                "python_version": "3.11.9",
                "packages": [
                    {
                        "nombre": nom,
                        "version": meta["version"],
                        "archivos_record": [f"{nom}/__init__.py"]
                        if meta["es_pure_python"]
                        else [f"{nom}/_ext.cp311-win_amd64.pyd"],
                        "record_hashes": {},
                    }
                    for nom, meta in sorted(COMPONENTES_COPYLEFT_REQUERIDOS.items())
                ],
            },
            "inventory.json": {
                "exe": {"sha256": inv_exe_sha, "bytes": len(exe_data)},
                "entries": [{"name": "VCRUNTIME140.dll" if runtime == "inventario" else "python311.dll"}],
            },
            "reconciliation_report.json": {
                **(
                    {}
                    if runtime == "ausente"
                    else {"windows_system_dlls": ["ucrtbase.dll"] if runtime == "informe" else []}
                ),
                "exe": {"sha256": exe_sha, "bytes": len(exe_data)},
                "packages_summary": {"redistributed": sorted(COMPONENTES_COPYLEFT_REQUERIDOS)},
            },
            "sbom.spdx.json": {
                "spdxVersion": "SPDX-2.3",
                "dataLicense": "CC0-1.0",
                "SPDXID": "SPDXRef-DOCUMENT",
                "packages": [
                    {
                        "SPDXID": "SPDXRef-Package-SkyClawApp-Exe",
                        "name": "SkyClawApp.exe",
                        "checksums": [{"algorithm": "SHA256", "checksumValue": exe_sha}],
                    },
                    *[
                        {"SPDXID": f"SPDXRef-Py-{nom}", "name": nom, "versionInfo": meta["version"]}
                        for nom, meta in sorted(COMPONENTES_COPYLEFT_REQUERIDOS.items())
                    ],
                ],
            },
        }
        hashes: dict[str, str] = {}
        for fn, obj in archivos.items():
            raw = json.dumps(obj).encode("utf-8")
            (bdir / fn).write_bytes(raw)
            hashes[fn] = _sha256_bytes(raw)

        inputs = {"requirements.lock": lock_rt_sha, "requirements-build.lock": lock_bd_sha}
        src_snap = {
            "commit": commit,
            "tree": tree,
            "source_tree_clean": True,
            "dirty_entries_count": 0,
            "inputs_sha256": inputs,
        }
        bm = {
            "schema_version": 2,
            "profile": profile,
            "build_mode": "controlled_certifiable",
            "smoke_passed": True,
            "git": {"commit": commit, "tree": tree, "source_tree_clean": True, "dirty_entries_count": 0},
            "source_identity": {
                "pre_build": src_snap,
                "post_build": src_snap,
                "mutated_during_build": False,
                "certifiable_controlled_build": certifiable,
            },
            "verdict": {
                "technical_build_valid": True,
                "certifiable_controlled_build": certifiable,
                "legal_gate_passed": True,
                "legal_blockers": [],
                "technical_blockers": [],
                "legal_certification": False,
                "source_mutated_during_build": False,
            },
            "spdx_internal_validation": {"passed": True, "errors": []},
            "artifacts": {
                "exe": {"name": "SkyClawApp.exe", "sha256": exe_sha, "bytes": len(exe_data)},
                "exe_sha256_json": {"path": "exe_sha256.json", "sha256": hashes["exe_sha256.json"]},
                "analysis_toc_json": {"path": "analysis_toc.json", "sha256": hashes["analysis_toc.json"]},
                "build_env_json": {"path": "build_env.json", "sha256": hashes["build_env.json"]},
                "inventory_json": {"path": "inventory.json", "sha256": hashes["inventory.json"]},
                "sbom_spdx_json": {"path": "sbom.spdx.json", "sha256": hashes["sbom.spdx.json"]},
                "reconciliation_report_json": {
                    "path": "reconciliation_report.json",
                    "sha256": hashes["reconciliation_report.json"],
                },
            },
            "lockfiles": {
                "runtime": {"path": "requirements.lock", "sha256": lock_rt_sha},
                "build": {"path": "requirements-build.lock", "sha256": lock_bd_sha},
            },
        }
        (bdir / "build_manifest.json").write_text(json.dumps(bm), encoding="utf-8")

    _escribir()
    ok = validar_identidad_build(build_dir=bdir, exe_path=exe_path, perfil="base", repo_root=REPO_ROOT)
    assert ok["commit_sha"] == commit

    # No alcanzar la publicación con una validación histórica ni con un bloqueo conocido.
    for campo, valor in (
        ("legal_gate_passed", False),
        ("legal_blockers", ["pendiente"]),
        ("technical_blockers", ["error"]),
    ):
        _escribir()
        ruta = bdir / "build_manifest.json"
        manifiesto = json.loads(ruta.read_text(encoding="utf-8"))
        manifiesto["verdict"][campo] = valor
        ruta.write_text(json.dumps(manifiesto), encoding="utf-8")
        with pytest.raises(EmpaquetadoCopyleftError, match="gate de publicación"):
            validar_identidad_build(build_dir=bdir, exe_path=exe_path, perfil="base", repo_root=REPO_ROOT)

    # Un informe anterior podía dar un verde con las DLL de Microsoft presentes.
    for caso in ("informe", "inventario", "ausente"):
        _escribir(runtime=caso)
        with pytest.raises(EmpaquetadoCopyleftError, match="runtime de Microsoft"):
            validar_identidad_build(build_dir=bdir, exe_path=exe_path, perfil="base", repo_root=REPO_ROOT)

    # Build no certificable
    _escribir(certifiable=False)
    with pytest.raises(EmpaquetadoCopyleftError, match="certifiable_controlled_build"):
        validar_identidad_build(build_dir=bdir, exe_path=exe_path, perfil="base", repo_root=REPO_ROOT)

    # Perfil mezclado
    _escribir(profile="native-parallax")
    with pytest.raises(EmpaquetadoCopyleftError, match="perfiles"):
        validar_identidad_build(build_dir=bdir, exe_path=exe_path, perfil="base", repo_root=REPO_ROOT)

    # Inventario de otro EXE
    _escribir(inv_exe_sha="9" * 64)
    with pytest.raises(EmpaquetadoCopyleftError, match="Mezcla de EXE"):
        validar_identidad_build(build_dir=bdir, exe_path=exe_path, perfil="base", repo_root=REPO_ROOT)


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
            allow_unauthenticated_local_bundle=True,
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
            allow_unauthenticated_local_bundle=True,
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


# ── R1 (B02-06, B02-07, B02-08, B02-10): Oráculos discriminantes re-sellados ──


def _resellar_zip_bundle(src_zip: Path, dst_zip: Path, mutador: Any) -> Path:
    """Aplica mutador(items) y recalcula SHA256SUMS.txt para aislar el control específico (B02-10)."""
    with zipfile.ZipFile(src_zip, "r") as zin:
        items = {info.filename: zin.read(info.filename) for info in zin.infolist()}
    mutador(items)
    items.pop("SHA256SUMS.txt", None)
    sum_lines = [f"{_sha256_bytes(items[k])}  {k}" for k in sorted(items)]
    items["SHA256SUMS.txt"] = ("\n".join(sum_lines) + "\n").encode("utf-8")
    with zipfile.ZipFile(dst_zip, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for k, v in sorted(items.items()):
            zout.writestr(k, v)
    return dst_zip


def test_b02_06_identidad_real_exe_sbom_evidencias_03b_schema2(tmp_path: Path) -> None:
    """B02-06: valida EXE real, hashes de los 6 artefactos 03B schema 2 y rechaza sustitución de SBOM/inventory/reconciliation."""
    from scripts.empaquetar_fuentes_copyleft import (
        COMPONENTES_COPYLEFT_REQUERIDOS,
        EmpaquetadoCopyleftError,
        _sha256_archivo,
        validar_identidad_build,
    )

    lock_rt_sha, _ = _sha256_archivo(REPO_ROOT / "requirements.lock")
    lock_bd_sha, _ = _sha256_archivo(REPO_ROOT / "requirements-build.lock")
    bdir = tmp_path / "build_03b"
    bdir.mkdir()
    exe_path = tmp_path / "SkyClawApp.exe"
    exe_bytes = b"MZ_REAL_EXE_CONTENT_03B"
    exe_path.write_bytes(exe_bytes)
    exe_sha = _sha256_bytes(exe_bytes)
    commit = "a" * 40
    tree = "b" * 40

    def _crear_evidencias(
        *,
        alterar_exe_disco: bool = False,
        sustituir_sbom: bool = False,
        alterar_inventory_mismo_exe: bool = False,
        alterar_tree_post: bool = False,
    ) -> dict[str, Any]:
        exe_sha_json = {"archivo": "SkyClawApp.exe", "sha256": exe_sha, "bytes": len(exe_bytes)}
        toc_json = {"entries": []}
        build_env_json = {
            "python_version": "3.11.9",
            "packages": [
                {
                    "nombre": nom,
                    "version": meta["version"],
                    "archivos_record": (
                        [f"{nom}/__init__.py"] if meta["es_pure_python"] else [f"{nom}/_ext.cp311-win_amd64.pyd"]
                    ),
                    "record_hashes": {f"{nom}-{meta['version']}.dist-info/WHEEL": "1" * 64},
                }
                for nom, meta in sorted(COMPONENTES_COPYLEFT_REQUERIDOS.items())
            ],
        }
        inv_json = {
            "schema_version": 1,
            "exe": {"sha256": exe_sha, "bytes": len(exe_bytes)},
            "entries": [{"name": "python311.dll"}],
        }
        rec_json = {
            "schema_version": 1,
            "windows_system_dlls": [],
            "exe": {"sha256": exe_sha, "bytes": len(exe_bytes)},
            "packages_summary": {"redistributed": sorted(COMPONENTES_COPYLEFT_REQUERIDOS)},
        }
        sbom_json = {
            "spdxVersion": "SPDX-2.3",
            "dataLicense": "CC0-1.0",
            "SPDXID": "SPDXRef-DOCUMENT",
            "packages": [
                {
                    "SPDXID": "SPDXRef-Package-SkyClawApp-Exe",
                    "name": "SkyClawApp.exe",
                    "checksums": [{"algorithm": "SHA256", "checksumValue": exe_sha}],
                },
                *[
                    {"SPDXID": f"SPDXRef-Py-{nom}", "name": nom, "versionInfo": meta["version"]}
                    for nom, meta in sorted(COMPONENTES_COPYLEFT_REQUERIDOS.items())
                ],
            ],
        }
        archivos = {
            "exe_sha256.json": exe_sha_json,
            "analysis_toc.json": toc_json,
            "build_env.json": build_env_json,
            "inventory.json": inv_json,
            "sbom.spdx.json": sbom_json,
            "reconciliation_report.json": rec_json,
        }
        hashes: dict[str, str] = {}
        for fn, obj in archivos.items():
            raw = (json.dumps(obj, sort_keys=True) + "\n").encode("utf-8")
            (bdir / fn).write_bytes(raw)
            hashes[fn] = _sha256_bytes(raw)

        inputs_sha = {"requirements.lock": lock_rt_sha, "requirements-build.lock": lock_bd_sha}
        pre = {
            "commit": commit,
            "tree": tree,
            "source_tree_clean": True,
            "dirty_entries_count": 0,
            "inputs_sha256": inputs_sha,
        }
        post = {
            "commit": commit,
            "tree": ("f" * 40) if alterar_tree_post else tree,
            "source_tree_clean": True,
            "dirty_entries_count": 0,
            "inputs_sha256": inputs_sha,
        }
        bm = {
            "schema_version": 2,
            "profile": "base",
            "build_mode": "controlled_certifiable",
            "smoke_passed": True,
            "git": {"commit": commit, "tree": tree, "source_tree_clean": True, "dirty_entries_count": 0},
            "source_identity": {
                "pre_build": pre,
                "post_build": post,
                "mutated_during_build": False,
                "certifiable_controlled_build": True,
            },
            "verdict": {
                "technical_build_valid": True,
                "certifiable_controlled_build": True,
                "legal_gate_passed": True,
                "legal_blockers": [],
                "technical_blockers": [],
                "legal_certification": False,
                "source_mutated_during_build": False,
            },
            "spdx_internal_validation": {"passed": True, "errors": []},
            "spdx_official_schema_validation": {"status": "passed", "errors": []},
            "lockfiles": {
                "runtime": {"path": "requirements.lock", "sha256": lock_rt_sha},
                "build": {"path": "requirements-build.lock", "sha256": lock_bd_sha},
            },
            "artifacts": {
                "exe": {"name": "SkyClawApp.exe", "sha256": exe_sha, "bytes": len(exe_bytes)},
                "exe_sha256_json": {"path": "exe_sha256.json", "sha256": hashes["exe_sha256.json"]},
                "analysis_toc_json": {"path": "analysis_toc.json", "sha256": hashes["analysis_toc.json"]},
                "build_env_json": {"path": "build_env.json", "sha256": hashes["build_env.json"]},
                "inventory_json": {"path": "inventory.json", "sha256": hashes["inventory.json"]},
                "sbom_spdx_json": {"path": "sbom.spdx.json", "sha256": hashes["sbom.spdx.json"]},
                "reconciliation_report_json": {
                    "path": "reconciliation_report.json",
                    "sha256": hashes["reconciliation_report.json"],
                },
            },
        }
        (bdir / "build_manifest.json").write_text(json.dumps(bm), encoding="utf-8")

        if alterar_exe_disco:
            exe_path.write_bytes(b"MZ_TAMPERED_EXE_ON_DISK")
        else:
            exe_path.write_bytes(exe_bytes)
        if sustituir_sbom:
            sbom_alt = dict(sbom_json)
            sbom_alt["name"] = "otro-sbom-valido"
            (bdir / "sbom.spdx.json").write_text(json.dumps(sbom_alt), encoding="utf-8")
        if alterar_inventory_mismo_exe:
            inv_alt = dict(inv_json)
            inv_alt["entries"] = [{"name": "inyectado.pyd"}]
            (bdir / "inventory.json").write_text(json.dumps(inv_alt), encoding="utf-8")
        return bm

    # Caso base válido
    _crear_evidencias()
    ok = validar_identidad_build(build_dir=bdir, exe_path=exe_path, perfil="base", repo_root=REPO_ROOT)
    assert ok["exe_sha256"] == exe_sha
    assert ok["tree_sha"] == tree

    # 1. EXE alterado en disco con JSON intactos
    _crear_evidencias(alterar_exe_disco=True)
    with pytest.raises(EmpaquetadoCopyleftError, match="EXE real"):
        validar_identidad_build(build_dir=bdir, exe_path=exe_path, perfil="base", repo_root=REPO_ROOT)

    # 2. SBOM sustituido por otro válido
    _crear_evidencias(sustituir_sbom=True)
    with pytest.raises(EmpaquetadoCopyleftError, match="sbom_spdx_json"):
        validar_identidad_build(build_dir=bdir, exe_path=exe_path, perfil="base", repo_root=REPO_ROOT)

    # 3. inventory.json alterado manteniendo mismo exe.sha256
    _crear_evidencias(alterar_inventory_mismo_exe=True)
    with pytest.raises(EmpaquetadoCopyleftError, match="inventory_json"):
        validar_identidad_build(build_dir=bdir, exe_path=exe_path, perfil="base", repo_root=REPO_ROOT)

    # 4. tree_sha mezclado entre pre_build y post_build con mismos locks
    _crear_evidencias(alterar_tree_post=True)
    with pytest.raises(EmpaquetadoCopyleftError, match="pre_build|post_build|tree"):
        validar_identidad_build(build_dir=bdir, exe_path=exe_path, perfil="base", repo_root=REPO_ROOT)


def test_b02_07_contrato_unico_resellado_y_cero_subprocesos_en_receptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B02-07/B02-10: verificador y receptor comparten contrato y matan paquetes re-sellados sin lanzar subprocesos."""
    import subprocess as _sp

    from scripts.recombinar_lgpl import (
        RecombinacionError,
        recombinar_desde_paquete,
        validar_archivo_comprimido_seguro,
        verificar_paquete_cumplimiento,
    )

    bundle_zip, _ = _construir_paquete_sintetico_valido(tmp_path)

    # Prohibir cualquier subprocess.run al rechazar entradas inválidas
    def _prohibido(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("No debe ejecutarse ningún subproceso ante un paquete inválido")

    monkeypatch.setattr(_sp, "run", _prohibido)

    # 1. Paquete re-sellado con componente duplicado
    def _dup_comp(items: dict[str, bytes]) -> None:
        m = json.loads(items["compliance_manifest.json"].decode("utf-8"))
        m["components"].append(dict(m["components"][0]))
        items["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

    z_dup_comp = _resellar_zip_bundle(bundle_zip, tmp_path / "res_dup_comp.zip", _dup_comp)
    res_dc = verificar_paquete_cumplimiento(z_dup_comp)
    assert res_dc["technical_bundle_valid"] is False
    assert any("duplicate_component" in e for e in res_dc["errors"])
    with pytest.raises(RecombinacionError):
        recombinar_desde_paquete(
            bundle_zip=z_dup_comp,
            work_dir=tmp_path / "w_dc",
            wheels_modificados=[],
            allow_unauthenticated_local_bundle=True,
            allow_unmodified_rebuild=True,
        )
    assert not (tmp_path / "w_dc" / "recombination_report.json").exists()

    # 2. Paquete re-sellado con versión alterada
    def _bad_ver(items: dict[str, bytes]) -> None:
        m = json.loads(items["compliance_manifest.json"].decode("utf-8"))
        m["components"][0]["version"] = "9.9.9"
        items["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

    z_bad_ver = _resellar_zip_bundle(bundle_zip, tmp_path / "res_bad_ver.zip", _bad_ver)
    res_bv = verificar_paquete_cumplimiento(z_bad_ver)
    assert res_bv["technical_bundle_valid"] is False
    assert any("version_mismatch" in e for e in res_bv["errors"])
    with pytest.raises(RecombinacionError):
        recombinar_desde_paquete(
            bundle_zip=z_bad_ver,
            work_dir=tmp_path / "w_bv",
            wheels_modificados=[],
            allow_unauthenticated_local_bundle=True,
            allow_unmodified_rebuild=True,
        )

    # 3. Paquete re-sellado con referencia externa en app_source_archive
    def _ext_ref(items: dict[str, bytes]) -> None:
        m = json.loads(items["compliance_manifest.json"].decode("utf-8"))
        m["app_source_archive"] = "../fuera.zip"
        items["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

    z_ext_ref = _resellar_zip_bundle(bundle_zip, tmp_path / "res_ext_ref.zip", _ext_ref)
    res_er = verificar_paquete_cumplimiento(z_ext_ref)
    assert res_er["technical_bundle_valid"] is False
    assert any("unsafe_manifest_ref" in e or "missing_app_source_archive" in e for e in res_er["errors"])

    # 4. SHA256SUMS.txt vacío y con entradas duplicadas
    z_empty_sums = tmp_path / "empty_sums.zip"
    with zipfile.ZipFile(bundle_zip, "r") as zin, zipfile.ZipFile(z_empty_sums, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info.filename, b"" if info.filename == "SHA256SUMS.txt" else zin.read(info.filename))
    res_es = verificar_paquete_cumplimiento(z_empty_sums)
    assert res_es["technical_bundle_valid"] is False
    assert any("empty_sha256sums" in e for e in res_es["errors"])

    z_dup_sums = tmp_path / "dup_sums.zip"
    with zipfile.ZipFile(bundle_zip, "r") as zin, zipfile.ZipFile(z_dup_sums, "w") as zout:
        for info in zin.infolist():
            if info.filename == "SHA256SUMS.txt":
                raw = zin.read(info.filename).decode("utf-8")
                first = raw.splitlines()[0]
                zout.writestr(info.filename, (raw + first + "\n").encode("utf-8"))
            else:
                zout.writestr(info.filename, zin.read(info.filename))
    res_ds = verificar_paquete_cumplimiento(z_dup_sums)
    assert res_ds["technical_bundle_valid"] is False
    assert any("duplicate_sha256sums_entry" in e for e in res_ds["errors"])

    # 5. Conflicto archivo/directorio en ZIP en ambos órdenes
    z_conf1 = tmp_path / "conf1.zip"
    with zipfile.ZipFile(z_conf1, "w") as zf:
        zf.writestr("pkg", b"soy archivo")
        zf.writestr("pkg/sub.py", b"soy hijo")
    assert any("file_dir_conflict" in e for e in validar_archivo_comprimido_seguro(z_conf1))

    z_conf2 = tmp_path / "conf2.zip"
    with zipfile.ZipFile(z_conf2, "w") as zf:
        zf.writestr("pkg/sub.py", b"soy hijo")
        zf.writestr("pkg", b"soy archivo")
    assert any("file_dir_conflict" in e for e in validar_archivo_comprimido_seguro(z_conf2))


def test_b02_08_wheel_record_completo_version_y_colision_multi_wheel(tmp_path: Path) -> None:
    """B02-08: exige cobertura 100% de RECORD, rechaza duplicados, versión incompatible y colisión entre 2 wheels."""
    from scripts.recombinar_lgpl import (
        RecombinacionError,
        inspeccionar_wheel_modificada,
        validar_colisiones_multi_wheel,
    )

    # 1. Archivo extra no listado en RECORD aunque el resto tenga hashes válidos
    w_unrec = tmp_path / "py7zr-1.1.3-py3-none-any-extra.whl"
    _crear_wheel_sintetica(
        w_unrec, pkg="py7zr", version="1.1.3", tag="py3-none-any", archivos_extra={"py7zr/a.py": b"A=1"}
    )
    with zipfile.ZipFile(w_unrec, "a") as zf:
        zf.writestr("py7zr/oculto_sin_record.py", b"SNEAKY=1")
    with pytest.raises(RecombinacionError, match="no registrados en RECORD|cobertura"):
        inspeccionar_wheel_modificada(w_unrec)

    # 2. Versión incompatible contra manifest
    w_ver = tmp_path / "py7zr-9.9.9-py3-none-any.whl"
    _crear_wheel_sintetica(
        w_ver, pkg="py7zr", version="9.9.9", tag="py3-none-any", archivos_extra={"py7zr/a.py": b"A=1"}
    )
    with pytest.raises(RecombinacionError, match="Versión"):
        inspeccionar_wheel_modificada(w_ver, expected_versions={"py7zr": "1.1.3"})
    # Política explícita: permitido solo con allow_different_version=True
    info_ver = inspeccionar_wheel_modificada(w_ver, expected_versions={"py7zr": "1.1.3"}, allow_different_version=True)
    assert info_ver["version"] == "9.9.9"

    # 3. Dos wheels LGPL distintas con archivo en colisión
    w_a = tmp_path / "py7zr-1.1.3-py3-none-any.whl"
    w_b = tmp_path / "multivolumefile-0.2.3-py3-none-any.whl"
    _crear_wheel_sintetica(
        w_a, pkg="py7zr", version="1.1.3", tag="py3-none-any", archivos_extra={"shared/collide.py": b"1"}
    )
    _crear_wheel_sintetica(
        w_b, pkg="multivolumefile", version="0.2.3", tag="py3-none-any", archivos_extra={"shared/collide.py": b"2"}
    )
    ia = inspeccionar_wheel_modificada(w_a)
    ib = inspeccionar_wheel_modificada(w_b)
    with pytest.raises(RecombinacionError, match="Colisión"):
        validar_colisiones_multi_wheel([ia, ib])


# ── R2 (B02-11, B02-12, B02-13): Instalación controlada, correspondencia compartida y aislamiento inicial ──


def test_b02_11_instalacion_locks_exige_require_hashes_no_deps_only_binary() -> None:
    """B02-11: ambas instalaciones de locks usan --require-hashes --no-deps --only-binary=:all: y la guía coincide."""
    from scripts.recombinar_lgpl import _construir_cmd_instalar_lock

    venv_py = Path("C:/fake/venv/Scripts/python.exe")
    for lock_name in ("requirements-build.lock", "requirements.lock", "requirements-native-parallax.lock"):
        cmd = _construir_cmd_instalar_lock(venv_py, lock_name)
        assert "--require-hashes" in cmd
        assert "--no-deps" in cmd
        assert "--only-binary=:all:" in cmd
        assert "-r" in cmd and lock_name in cmd

    guide = GUIDE_PATH.read_text(encoding="utf-8")
    assert "--require-hashes --no-deps --only-binary=:all:" in guide


def test_b02_12_verificacion_compartida_correspondencia_pkg_info_locks_y_autenticidad(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B02-12: pack/verify/receptor rechazan PKG-INFO falso, hash fuera de lock, falta de lock/ABI y falta de hash externo."""
    import subprocess as _sp

    from scripts.recombinar_lgpl import (
        RecombinacionError,
        recombinar_desde_paquete,
        verificar_paquete_cumplimiento,
    )

    bundle_zip, _ = _construir_paquete_sintetico_valido(tmp_path)
    bundle_sha = _sha256_bytes(bundle_zip.read_bytes())

    def _prohibido(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("No debe ejecutarse ningún subproceso ante entrada inválida (B02-12)")

    monkeypatch.setattr(_sp, "run", _prohibido)

    # 1. Sin expected_bundle_sha256 ni consentimiento explícito de modo local no autenticado -> falla cerrado
    with pytest.raises(RecombinacionError, match="expected-bundle-sha256|autenticidad|no autenticado"):
        recombinar_desde_paquete(
            bundle_zip=bundle_zip,
            work_dir=tmp_path / "w_no_auth",
            wheels_modificados=[],
            allow_unmodified_rebuild=True,
        )
    assert not (tmp_path / "w_no_auth" / "recombination_report.json").exists()

    # 2. Sustituir sdist por otro TAR seguro con PKG-INFO de nombre/versión incorrectos y re-sellar
    wrong_tar = tmp_path / "wrong_pkg_info.tar.gz"
    wrong_sha = _crear_tar_gz_simple(
        wrong_tar,
        {"evilpkg-9.9.9/PKG-INFO": b"Metadata-Version: 2.1\nName: evilpkg\nVersion: 9.9.9\n"},
    )
    wrong_bytes = wrong_tar.read_bytes()

    def _mut_wrong_pkg_info(items: dict[str, bytes]) -> None:
        items["sources/lgpl/py7zr-1.1.3.tar.gz"] = wrong_bytes
        m = json.loads(items["compliance_manifest.json"].decode("utf-8"))
        for c in m["components"]:
            if c["name"] == "py7zr":
                c["sdist_sha256"] = wrong_sha
                c["sdist_bytes"] = len(wrong_bytes)
        items["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

    z_wp = _resellar_zip_bundle(bundle_zip, tmp_path / "res_wrong_pkg.zip", _mut_wrong_pkg_info)
    r_wp = verificar_paquete_cumplimiento(z_wp)
    assert r_wp["technical_bundle_valid"] is False
    assert any("sdist_pkg_info_mismatch" in e for e in r_wp["errors"])
    assert not any("sha256sums_mismatch" in e for e in r_wp["errors"])
    with pytest.raises(RecombinacionError):
        recombinar_desde_paquete(
            bundle_zip=z_wp,
            work_dir=tmp_path / "w_wp",
            wheels_modificados=[],
            expected_bundle_sha256=_sha256_bytes(z_wp.read_bytes()),
            allow_unmodified_rebuild=True,
        )

    # 3. sdist con PKG-INFO válido (py7zr==1.1.3) pero hash ausente del lock del perfil dentro de app_source, re-sellado
    unpinned_tar = tmp_path / "unpinned_py7zr.tar.gz"
    unpinned_sha = _crear_tar_gz_simple(
        unpinned_tar,
        {
            "py7zr-1.1.3/PKG-INFO": b"Metadata-Version: 2.1\nName: py7zr\nVersion: 1.1.3\n",
            "py7zr-1.1.3/EXTRA.txt": b"hash_no_en_lock\n",
        },
    )
    unpinned_bytes = unpinned_tar.read_bytes()

    def _mut_unpinned(items: dict[str, bytes]) -> None:
        items["sources/lgpl/py7zr-1.1.3.tar.gz"] = unpinned_bytes
        m = json.loads(items["compliance_manifest.json"].decode("utf-8"))
        for c in m["components"]:
            if c["name"] == "py7zr":
                c["sdist_sha256"] = unpinned_sha
                c["sdist_bytes"] = len(unpinned_bytes)
        items["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

    z_up = _resellar_zip_bundle(bundle_zip, tmp_path / "res_unpinned.zip", _mut_unpinned)
    r_up = verificar_paquete_cumplimiento(z_up)
    assert r_up["technical_bundle_valid"] is False
    assert any("sdist_hash_not_in_lock" in e for e in r_up["errors"])
    assert not any("sha256sums_mismatch" in e for e in r_up["errors"])

    # 4. Omitir distribution_abi obligatorio y re-sellar
    def _mut_no_abi(items: dict[str, bytes]) -> None:
        m = json.loads(items["compliance_manifest.json"].decode("utf-8"))
        m["components"][0].pop("distribution_abi", None)
        items["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

    z_na = _resellar_zip_bundle(bundle_zip, tmp_path / "res_no_abi.zip", _mut_no_abi)
    r_na = verificar_paquete_cumplimiento(z_na)
    assert r_na["technical_bundle_valid"] is False
    assert any("missing_distribution_abi" in e for e in r_na["errors"])

    # 5. Omitir requirements.lock dentro de app_source y re-sellar
    def _mut_no_lock(items: dict[str, bytes]) -> None:
        m = json.loads(items["compliance_manifest.json"].decode("utf-8"))
        app_rel = m["app_source_archive"]
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(items[app_rel]), "r") as zin, zipfile.ZipFile(buf, "w") as zout:
            for info in zin.infolist():
                if info.filename != "requirements.lock":
                    zout.writestr(info.filename, zin.read(info.filename))
        new_app = buf.getvalue()
        items[app_rel] = new_app
        m["app_source_sha256"] = _sha256_bytes(new_app)
        items["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

    z_nl = _resellar_zip_bundle(bundle_zip, tmp_path / "res_no_lock.zip", _mut_no_lock)
    r_nl = verificar_paquete_cumplimiento(z_nl)
    assert r_nl["technical_bundle_valid"] is False
    assert any("app_source_missing:requirements.lock" in e for e in r_nl["errors"])
    assert bundle_sha  # referencia usada


def test_b02_13_aislamiento_inicial_interprete_x64_windows_y_entorno_saneado(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B02-13: rechaza ARM64/Linux/PyPy/3.12 y sanea entorno en sonda inicial y creación de venv."""
    import subprocess as _sp

    from scripts.recombinar_lgpl import (
        RecombinacionError,
        _entorno_subproceso_base_limpio,
        _verificar_interprete_objetivo,
    )

    monkeypatch.setenv("PYTHONPATH", "C:\\contaminado")
    monkeypatch.setenv("PYTHONHOME", "C:\\mal_home")
    monkeypatch.setenv("PIP_EXTRA_INDEX_URL", "https://evil.invalid/simple")
    monkeypatch.setenv("SETUPTOOLS_SCM_PRETEND_VERSION", "9.9.9")

    env_base = _entorno_subproceso_base_limpio()
    assert "PYTHONPATH" not in env_base
    assert "PYTHONHOME" not in env_base
    assert "PIP_EXTRA_INDEX_URL" not in env_base
    assert "SETUPTOOLS_SCM_PRETEND_VERSION" not in env_base
    assert env_base["PYTHONNOUSERSITE"] == "1"

    fake_py = tmp_path / "python.exe"
    fake_py.write_bytes(b"MZ")
    llamadas: list[dict[str, Any]] = []

    def _simular_probe(payload: dict[str, Any]) -> Any:
        def _fake_run(cmd: Any, **kwargs: Any) -> _sp.CompletedProcess[str]:
            llamadas.append({"cmd": list(cmd), "env": dict(kwargs.get("env") or {})})
            return _sp.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

        return _fake_run

    # Caso válido: CPython 3.11.9 Windows AMD64 64-bit
    monkeypatch.setattr(
        _sp,
        "run",
        _simular_probe(
            {
                "major": 3,
                "minor": 11,
                "micro": 9,
                "version": "3.11.9",
                "implementation": "CPython",
                "system": "Windows",
                "machine": "AMD64",
                "bits": 64,
            }
        ),
    )
    info = _verificar_interprete_objetivo(fake_py)
    assert info["version"] == "3.11.9"
    assert info["compatibility_policy"] == "CPython 3.11.x Windows AMD64 (64-bit)"
    assert "PYTHONPATH" not in llamadas[-1]["env"]
    assert llamadas[-1]["env"]["PYTHONNOUSERSITE"] == "1"

    # Negativos: ARM64, Linux, 3.12, PyPy
    for bad in (
        {
            "major": 3,
            "minor": 11,
            "micro": 9,
            "version": "3.11.9",
            "implementation": "CPython",
            "system": "Windows",
            "machine": "ARM64",
            "bits": 64,
        },
        {
            "major": 3,
            "minor": 11,
            "micro": 9,
            "version": "3.11.9",
            "implementation": "CPython",
            "system": "Linux",
            "machine": "AMD64",
            "bits": 64,
        },
        {
            "major": 3,
            "minor": 12,
            "micro": 1,
            "version": "3.12.1",
            "implementation": "CPython",
            "system": "Windows",
            "machine": "AMD64",
            "bits": 64,
        },
        {
            "major": 3,
            "minor": 11,
            "micro": 9,
            "version": "3.11.9",
            "implementation": "PyPy",
            "system": "Windows",
            "machine": "AMD64",
            "bits": 64,
        },
    ):
        monkeypatch.setattr(_sp, "run", _simular_probe(bad))
        with pytest.raises(RecombinacionError, match="Intérprete incompatible"):
            _verificar_interprete_objetivo(fake_py)


def test_pkg01_exige_lockfiles_sha256_y_sdist_bytes_obligatorios_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PKG-01 (BLK-09): exige lockfiles_sha256 y sdist_bytes válidos, resella negativos, sin subprocesos ni reporte."""
    import subprocess as _sp

    from scripts.recombinar_lgpl import (
        RecombinacionError,
        recombinar_desde_paquete,
        verificar_paquete_cumplimiento,
    )

    # Arrange — Paquetes válidos de ambos perfiles con locks de runtime distintos
    bundle_base, _ = _construir_paquete_sintetico_valido(tmp_path / "base_ok")
    res_base = verificar_paquete_cumplimiento(
        bundle_base, expected_bundle_sha256=_sha256_bytes(bundle_base.read_bytes())
    )
    assert res_base["technical_bundle_valid"] is True

    def _mut_a_native_parallax(items: dict[str, bytes]) -> None:
        m = json.loads(items["compliance_manifest.json"].decode("utf-8"))
        m["profile"] = "native-parallax"
        app_rel = m["app_source_archive"]
        buf = io.BytesIO()
        np_lock_bytes = b""
        with zipfile.ZipFile(io.BytesIO(items[app_rel]), "r") as zin, zipfile.ZipFile(buf, "w") as zout:
            for info in zin.infolist():
                data = zin.read(info.filename)
                if info.filename == "requirements-native-parallax.lock":
                    # Contenido y hash distintos a requirements.lock para discriminar perfil
                    data = data + b"# perfil=native-parallax\n"
                    np_lock_bytes = data
                zout.writestr(info.filename, data)
        new_app = buf.getvalue()
        items[app_rel] = new_app
        m["app_source_sha256"] = _sha256_bytes(new_app)
        m["lockfiles_sha256"]["runtime"] = _sha256_bytes(np_lock_bytes)
        items["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

    bundle_np = _resellar_zip_bundle(
        bundle_base, tmp_path / "SkyClawApp-0.2.4-native-parallax-compliance-sources.zip", _mut_a_native_parallax
    )
    res_np = verificar_paquete_cumplimiento(bundle_np, expected_bundle_sha256=_sha256_bytes(bundle_np.read_bytes()))
    assert res_np["technical_bundle_valid"] is True

    def _prohibido(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("No debe ejecutarse ningún subproceso ante entrada rechazada (PKG-01)")

    monkeypatch.setattr(_sp, "run", _prohibido)

    # Casos negativos de lockfiles_sha256 parametrizados para AMBOS perfiles (4792149900)
    casos_lockfiles: list[tuple[str, Any, str]] = [
        ("ausente", "__POP__", "missing_lockfiles_sha256"),
        ("none", None, "missing_lockfiles_sha256"),
        ("lista", ["abc"], "invalid_lockfiles_sha256_type"),
        ("bool", True, "invalid_lockfiles_sha256_type"),
        ("runtime_ausente", {"build": "a" * 64}, "invalid_lockfile_runtime_sha256"),
        ("runtime_invalido", {"runtime": "no-es-sha256", "build": "a" * 64}, "invalid_lockfile_runtime_sha256"),
        ("build_none", {"runtime": "a" * 64, "build": None}, "invalid_lockfile_build_sha256"),
        ("build_mismatch", {"runtime": "__KEEP__", "build": "0" * 64}, "lockfile_build_sha256_mismatch"),
    ]
    for bundle_origen, etiqueta_perfil in ((bundle_base, "base"), (bundle_np, "np")):
        for idx, (etiqueta, valor_lock, error_esperado) in enumerate(casos_lockfiles):

            def _mut_lock(items: dict[str, bytes], v: Any = valor_lock) -> None:
                m = json.loads(items["compliance_manifest.json"].decode("utf-8"))
                if v == "__POP__":
                    m.pop("lockfiles_sha256", None)
                elif isinstance(v, dict) and v.get("runtime") == "__KEEP__":
                    m["lockfiles_sha256"] = {"runtime": m["lockfiles_sha256"]["runtime"], "build": v["build"]}
                else:
                    m["lockfiles_sha256"] = v
                items["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

            z_mut = _resellar_zip_bundle(
                bundle_origen, tmp_path / f"mut_lock_{etiqueta_perfil}_{idx}_{etiqueta}.zip", _mut_lock
            )
            r_mut = verificar_paquete_cumplimiento(z_mut)
            assert r_mut["technical_bundle_valid"] is False, f"Debió fallar {etiqueta_perfil}:{etiqueta}"
            assert not any("sha256sums_mismatch" in e for e in r_mut["errors"]), (
                f"Fallo por checksum en {etiqueta_perfil}:{etiqueta}"
            )
            assert any(error_esperado in e for e in r_mut["errors"]), f"{etiqueta_perfil}:{etiqueta}: {r_mut['errors']}"

            w_dir = tmp_path / f"w_lock_{etiqueta_perfil}_{idx}_{etiqueta}"
            with pytest.raises(RecombinacionError):
                recombinar_desde_paquete(
                    bundle_zip=z_mut,
                    work_dir=w_dir,
                    wheels_modificados=[],
                    expected_bundle_sha256=_sha256_bytes(z_mut.read_bytes()),
                    allow_unmodified_rebuild=True,
                )
            assert not (w_dir / "recombination_report.json").exists()

    # Discriminante (4792161000): eliminar lock de runtime dentro del ZIP anidado app_source (con y sin lockfiles_sha256)
    for quitar_lockfiles in (False, True):

        def _mut_sin_lock_en_app(items: dict[str, bytes], drop_lf: bool = quitar_lockfiles) -> None:
            m = json.loads(items["compliance_manifest.json"].decode("utf-8"))
            app_rel = m["app_source_archive"]
            buf = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(items[app_rel]), "r") as zin, zipfile.ZipFile(buf, "w") as zout:
                for info in zin.infolist():
                    if info.filename != "requirements-native-parallax.lock":
                        zout.writestr(info.filename, zin.read(info.filename))
            new_app = buf.getvalue()
            items[app_rel] = new_app
            m["app_source_sha256"] = _sha256_bytes(new_app)
            if drop_lf:
                m.pop("lockfiles_sha256", None)
            items["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

        z_disc = _resellar_zip_bundle(
            bundle_np, tmp_path / f"mut_disc_drop_lf_{quitar_lockfiles}.zip", _mut_sin_lock_en_app
        )
        r_disc = verificar_paquete_cumplimiento(z_disc)
        assert r_disc["technical_bundle_valid"] is False
        assert not any("sha256sums_mismatch" in e for e in r_disc["errors"])
        assert any("app_source_missing:requirements-native-parallax.lock" in e for e in r_disc["errors"])
        if quitar_lockfiles:
            assert any("missing_lockfiles_sha256" in e for e in r_disc["errors"])

    # Casos negativos de sdist_bytes cubriendo componentes LGPL y MPL reales del paquete (4792149909)
    casos_sdist_bytes: list[tuple[str, Any, str]] = [
        ("ausente", "__POP__", "missing_sdist_bytes"),
        ("none", None, "missing_sdist_bytes"),
        ("bool_true", True, "invalid_sdist_bytes"),
        ("bool_false", False, "invalid_sdist_bytes"),
        ("str", "123", "invalid_sdist_bytes"),
        ("cero", 0, "invalid_sdist_bytes"),
        ("negativo", -5, "invalid_sdist_bytes"),
        ("mismatch", 999999, "sdist_size_mismatch"),
    ]
    for comp_nom in ("py7zr", "pybcj", "certifi", "meteorjson"):
        for idx, (etiqueta, valor_bytes, error_base) in enumerate(casos_sdist_bytes):
            error_esperado = f"{error_base}:{comp_nom}"

            def _mut_bytes(items: dict[str, bytes], v: Any = valor_bytes, target: str = comp_nom) -> None:
                m = json.loads(items["compliance_manifest.json"].decode("utf-8"))
                for c in m["components"]:
                    if c["name"] == target:
                        if v == "__POP__":
                            c.pop("sdist_bytes", None)
                        else:
                            c["sdist_bytes"] = v
                items["compliance_manifest.json"] = json.dumps(m).encode("utf-8")

            z_mut = _resellar_zip_bundle(
                bundle_base, tmp_path / f"mut_bytes_{comp_nom}_{idx}_{etiqueta}.zip", _mut_bytes
            )
            r_mut = verificar_paquete_cumplimiento(z_mut)
            assert r_mut["technical_bundle_valid"] is False, f"Debió fallar {comp_nom}:{etiqueta}"
            assert not any("sha256sums_mismatch" in e for e in r_mut["errors"]), (
                f"Fallo por checksum en {comp_nom}:{etiqueta}"
            )
            assert any(error_esperado in e for e in r_mut["errors"]), f"{comp_nom}:{etiqueta}: {r_mut['errors']}"

            w_dir = tmp_path / f"w_bytes_{comp_nom}_{idx}_{etiqueta}"
            with pytest.raises(RecombinacionError):
                recombinar_desde_paquete(
                    bundle_zip=z_mut,
                    work_dir=w_dir,
                    wheels_modificados=[],
                    expected_bundle_sha256=_sha256_bytes(z_mut.read_bytes()),
                    allow_unmodified_rebuild=True,
                )
            assert not (w_dir / "recombination_report.json").exists()


# ── PR-LIC-07: fetch-sources verificado por hash y versión dinámica hatch-vcs ──


def test_lic07_fetch_sources_verifica_hashes_y_rechaza_url_no_https_o_hash_distinto(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR-LIC-07: descargar_sdists_verificados exige HTTPS, hash exacto del lockfile y PKG-INFO válido."""
    import io
    import tarfile

    from scripts import empaquetar_fuentes_copyleft as emp

    tarballs: dict[str, bytes] = {}
    hashes_lock: dict[str, str] = {}
    lock_lines: list[str] = []
    for nombre, meta in sorted(emp.COMPONENTES_COPYLEFT_REQUERIDOS.items()):
        ver = meta["version"]
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            pkg_info = f"Metadata-Version: 2.1\nName: {nombre}\nVersion: {ver}\n".encode()
            ti = tarfile.TarInfo(name=f"{nombre}-{ver}/PKG-INFO")
            ti.size = len(pkg_info)
            tf.addfile(ti, io.BytesIO(pkg_info))
        raw = buf.getvalue()
        sha = _sha256_bytes(raw)
        tarballs[f"{nombre}-{ver}.tar.gz"] = raw
        hashes_lock[nombre] = sha
        lock_lines.append(f"{nombre}=={ver} \\\n    --hash=sha256:{sha}\n")

    lock_path = tmp_path / "test.lock"
    lock_path.write_text("\n".join(lock_lines), encoding="utf-8")

    class _FakeResp:
        def __init__(self, payload: bytes, final_url: str = "https://files.pythonhosted.org/ok.tar.gz") -> None:
            self._payload = payload
            self._final_url = final_url

        def read(self) -> bytes:
            return self._payload

        def geturl(self) -> str:
            return self._final_url

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    modo = {"corromper": False, "http_inseguro": False, "redir_http": False}

    class _FakeOpener:
        def open(self, url: str, timeout: int = 30) -> _FakeResp:
            if url.endswith("/json"):
                partes = url.rstrip("/").split("/")
                nom, ver = partes[-3], partes[-2]
                fn = f"{nom}-{ver}.tar.gz"
                esquema = "http" if modo["http_inseguro"] else "https"
                payload = {
                    "urls": [
                        {
                            "packagetype": "sdist",
                            "filename": fn,
                            "url": f"{esquema}://files.pythonhosted.org/packages/{fn}",
                            "digests": {"sha256": hashes_lock[nom]},
                        }
                    ]
                }
                return _FakeResp(json.dumps(payload).encode("utf-8"), final_url=url)
            fn = url.rsplit("/", 1)[-1]
            raw = tarballs[fn]
            if modo["corromper"] and fn.startswith("py7zr-"):
                raw = raw + b"CORRUPTED"
            final = f"http://insecure.invalid/{fn}" if modo["redir_http"] else url
            return _FakeResp(raw, final_url=final)

    monkeypatch.setattr(emp.urllib.request, "build_opener", lambda *_a, **_k: _FakeOpener())

    out_ok = tmp_path / "sdists_ok"
    res = emp.descargar_sdists_verificados(lockfile_path=lock_path, out_dir=out_ok)
    assert len(res) == len(emp.COMPONENTES_COPYLEFT_REQUERIDOS)
    for nombre, meta in emp.COMPONENTES_COPYLEFT_REQUERIDOS.items():
        assert (out_ok / f"{nombre}-{meta['version']}.tar.gz").is_file()

    modo["corromper"] = True
    with pytest.raises(emp.EmpaquetadoCopyleftError, match="SHA-256|hash"):
        emp.descargar_sdists_verificados(lockfile_path=lock_path, out_dir=tmp_path / "sdists_bad_sha")
    modo["corromper"] = False

    modo["http_inseguro"] = True
    with pytest.raises(emp.EmpaquetadoCopyleftError, match="HTTPS"):
        emp.descargar_sdists_verificados(lockfile_path=lock_path, out_dir=tmp_path / "sdists_http")
    modo["http_inseguro"] = False

    # Redirección HTTPS -> HTTP también debe rechazarse (fail-closed)
    modo["redir_http"] = True
    with pytest.raises(emp.EmpaquetadoCopyleftError, match="HTTPS"):
        emp.descargar_sdists_verificados(lockfile_path=lock_path, out_dir=tmp_path / "sdists_redir")
    modo["redir_http"] = False

    # _HttpsOnlyRedirectHandler rechaza directamente cualquier newurl no-HTTPS
    handler = emp._HttpsOnlyRedirectHandler()
    with pytest.raises(emp.EmpaquetadoCopyleftError, match="HTTPS"):
        handler.redirect_request(
            emp.urllib.request.Request("https://pypi.org/x"), None, 302, "Found", {}, "http://evil.invalid/x"
        )


def test_lic07_resolver_version_dinamica_acepta_app_version_y_bloquea_discrepancia_estatica() -> None:
    """PR-LIC-07: con dynamic=['version'] acepta --app-version de release; con versión estática rechaza discrepancias."""
    from scripts import empaquetar_fuentes_copyleft as emp

    pyproj_dinamico = b'[project]\nname = "sky-claw"\ndynamic = ["version"]\n'
    pyproj_estatico = b'[project]\nname = "sky-claw"\nversion = "0.2.4"\n'

    assert emp._resolver_version_app_desde_pyproject(pyproj_dinamico, app_version="9.8.7") == "9.8.7"
    # Sin --app-version cae al fallback, que es el mismo literal que sky_claw.__version__ en el exe congelado
    # (lo congela tests/test_version_de_release.py).
    assert emp._resolver_version_app_desde_pyproject(pyproj_dinamico, app_version=None) == "0.3.0"
    assert emp._resolver_version_app_desde_pyproject(pyproj_estatico, app_version="0.2.4") == "0.2.4"
    with pytest.raises(emp.EmpaquetadoCopyleftError, match="discrepa"):
        emp._resolver_version_app_desde_pyproject(pyproj_estatico, app_version="0.3.0")


def test_guia_identifica_la_licencia_de_la_aplicacion_y_del_binario_combinado() -> None:
    """El usuario que recompila debe poder distinguir la aplicación de las bibliotecas de terceros."""
    import tomllib

    declaration = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["license"]
    source, combined = declaration.split(" AND ")
    assert (source, combined) == ("GPL-3.0-or-later", "GPL-3.0-only")
    notices = WORK_NOTICES.read_text(encoding="utf-8")
    guide = GUIDE_PATH.read_text(encoding="utf-8")
    own = guide.split("app_source/sky_claw_", 1)[1].split("sources/lgpl/", 1)[0]
    for identifier in (source, combined, "auto_parallax_regla.py"):
        assert identifier in notices and identifier in own
    assert "`MIT`" not in own
