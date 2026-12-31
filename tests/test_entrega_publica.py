"""Las entregas públicas se validan antes de hacer visible ningún adjunto."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest

from tests.test_copyleft_compliance_bundle import _construir_paquete_sintetico_valido, _resellar_zip_bundle
from tests.test_release_smoke_wiring import _cargar_workflows

COMMIT = "a" * 40
VERSION = "0.2.4"
RAIZ = Path(__file__).resolve().parents[1]
SVG_DEL_TEMA = (
    "sky_claw/app/gui/assets/dragon_hielo.svg",
    "sky_claw/app/gui/assets/esquina.svg",
    "sky_claw/app/gui/assets/medallas.svg",
)
RECURSOS_DE_VOZ = ("sky_claw/app/gui/assets/voz.js", "sky_claw/app/gui/assets/PrepararVoz.ps1")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _preparar(tmp_path: Path, perfil: str = "base", extra: str | None = None, *, omitir: str | None = None) -> Path:
    carpeta = tmp_path / perfil
    carpeta.mkdir()
    z, _ = _construir_paquete_sintetico_valido(tmp_path)
    exe = carpeta / ("SkyClawApp.exe" if perfil == "base" else "SkyClawApp-native-parallax.exe")
    exe.write_bytes(b"exe de " + perfil.encode())
    sbom = carpeta / f"sky-claw-{VERSION}-{perfil}-sbom.spdx.json"
    sbom.write_bytes(b'{"spdxVersion":"SPDX-2.3"}')
    zip_fuentes = carpeta / f"SkyClawApp-{VERSION}-{perfil}-compliance-sources.zip"

    def vincular(items: dict[str, bytes]) -> None:
        m = json.loads(items["compliance_manifest.json"])
        m.update(
            profile=perfil,
            exe_bytes=exe.stat().st_size,
            exe_sha256=_sha(exe.read_bytes()),
            evidence_03b_sha256={"sbom_spdx_json": _sha(sbom.read_bytes())},
        )
        path = m["app_source_archive"]
        memoria = io.BytesIO(items[path])
        with zipfile.ZipFile(memoria, "a") as app:
            app.comment = COMMIT.encode()
            for entry in (
                "LICENSE",
                "sky_claw/__main__.py",
                "scripts/sqlite_fijado.py",
                "scripts/runtime_windows.py",
                "scripts/compilar_numpy_windows.py",
                "scripts/numpy_build_windows.txt",
                "scripts/smoke_frozen_executable.py",
                "uv.lock",
                "scripts/build_controlado.py",
                "scripts/empaquetar_fuentes_copyleft.py",
                "scripts/verificar_entrega.py",
                ".github/workflows/release.yml",
            ):
                app.writestr(entry, "contenido")
            for recurso in (*SVG_DEL_TEMA, *RECURSOS_DE_VOZ):
                if recurso != omitir:
                    app.writestr(recurso, (RAIZ / recurso).read_bytes())
            if extra:
                app.writestr(extra, b"elemento externo")
        items[path] = memoria.getvalue()
        m["app_source_sha256"] = _sha(items[path])
        items["compliance_manifest.json"] = json.dumps(m).encode()

    _resellar_zip_bundle(z, zip_fuentes, vincular)
    for f in (exe, zip_fuentes):
        (carpeta / f"{f.name}.bundle.json").write_text('{"mediaType":"application/test"}', encoding="utf-8")
    return carpeta


def test_el_ensayo_manual_no_se_convierte_en_descarga_de_binarios() -> None:
    jobs = _cargar_workflows()["release.yml"]["jobs"]
    pasos = jobs["build-profile"]["steps"]
    (upload,) = [s for s in pasos if s.get("uses", "").startswith("actions/upload-artifact@")]
    assert upload.get("if") == "github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')"
    assert upload["with"]["if-no-files-found"] == "error"
    assert any("scripts/verificar_entrega.py perfil" in s.get("run", "") for s in pasos[: pasos.index(upload)])


def test_publica_solo_tras_cotejar_el_borrador_y_la_lista_cerrada() -> None:
    pasos = _cargar_workflows()["release.yml"]["jobs"]["publish"]["steps"]
    (crear,) = [s for s in pasos if s.get("name") == "Create GitHub Release"]
    assert crear["with"].get("draft") is True
    assert crear["with"]["overwrite_files"] is False
    assert crear["with"]["fail_on_unmatched_files"] is True
    assert crear["with"]["files"] == "$" + "{{ steps.validated.outputs.files }}"
    assert crear["with"]["body_path"] == "release.md"
    pre = "\n".join(s.get("run", "") for s in pasos[: pasos.index(crear)])
    post = "\n".join(s.get("run", "") for s in pasos[pasos.index(crear) + 1 :])
    assert "scripts/verificar_entrega.py lote" in pre and "gh api --paginate" in pre
    assert post.index("scripts/verificar_entrega.py borrador") < post.index("--method PATCH")
    assert "draft=false" in post


def test_el_archivo_real_del_commit_pasa_el_mismo_control_que_la_entrega(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El ZIP sintético no revela que un recurso nuevo del producto quedó fuera de la lista permitida."""
    from scripts.verificar_entrega import verificar_archivo_fuentes

    from scripts import build_controlado as build
    from scripts import empaquetar_fuentes_copyleft as pack

    if not (RAIZ / ".git").exists():
        pytest.skip("Distribución sin metadatos de Git")
    # El directorio de trabajo no basta si nos invoca un hook de otro repositorio.
    for clave in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_INDEX_FILE"):
        monkeypatch.setenv(clave, str(tmp_path / "otro" / clave))
    identidad = build.capturar_identidad_fuente(
        RAIZ, lock_runtime_path=RAIZ / "requirements.lock", lock_build_path=RAIZ / "requirements-build.lock"
    )
    commit = identidad["commit"]
    assert commit != "UNKNOWN" and build._estado_git(RAIZ)["commit"] == commit
    pack._verificar_git_commit_y_tree(RAIZ, commit_sha=commit, tree_sha=identidad["tree"])
    archivo = tmp_path / "fuentes.zip"
    pack._archivar_fuentes_git(RAIZ, commit, archivo)
    with zipfile.ZipFile(archivo) as fuentes:
        assert sorted(n for n in fuentes.namelist() if n.lower().endswith(".svg")) == list(SVG_DEL_TEMA)
        verificar_archivo_fuentes(fuentes, commit)


def test_un_directorio_sin_git_no_puede_atribuirse_el_commit_de_otro(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import build_controlado as build
    from scripts import empaquetar_fuentes_copyleft as pack

    if not (RAIZ / ".git").exists():
        pytest.skip("Distribución sin metadatos de Git")
    origen = build.capturar_identidad_fuente(
        RAIZ, lock_runtime_path=RAIZ / "requirements.lock", lock_build_path=RAIZ / "requirements-build.lock"
    )
    assert origen["commit"] != "UNKNOWN"
    raiz = tmp_path / "sin-repositorio"
    raiz.mkdir()
    # Impide que Git ascienda hasta un repositorio que contenga el directorio temporal.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setenv("GIT_DIR", str(RAIZ / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(RAIZ))
    identidad = build.capturar_identidad_fuente(
        raiz, lock_runtime_path=raiz / "requirements.lock", lock_build_path=raiz / "requirements-build.lock"
    )
    for lectura in (identidad, build._estado_git(raiz)):
        assert lectura["commit"] == "UNKNOWN"
        assert lectura["source_tree_clean"] is False
    with pytest.raises(pack.EmpaquetadoCopyleftError, match="no existe"):
        pack._verificar_git_commit_y_tree(raiz, commit_sha=origen["commit"], tree_sha=origen["tree"])
    with pytest.raises(pack.EmpaquetadoCopyleftError, match="git archive"):
        pack._archivar_fuentes_git(raiz, origen["commit"], tmp_path / "ajeno.zip")


def test_las_variables_locales_de_git_no_pasan_a_los_procesos_de_entrega(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import build_controlado as build

    locales = set(
        subprocess.check_output(
            ["git", "rev-parse", "--local-env-vars"], text=True, env=build.entorno_git_fuentes(), timeout=30
        ).splitlines()
    )
    locales.update({"GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"})
    for clave in locales:
        monkeypatch.setenv(clave, "ajeno")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    for entorno in (build.entorno_git_fuentes(), build._entorno_limpio_base(), build._entorno_pip_controlado(tmp_path)):
        assert not (locales - {"GIT_NO_REPLACE_OBJECTS"}) & entorno.keys()
        assert entorno["GIT_NO_REPLACE_OBJECTS"] == "1"
        assert entorno["GIT_TERMINAL_PROMPT"] == "0"
    assert all(os.environ[clave] == "ajeno" for clave in locales)


@pytest.mark.parametrize("perfil", ["base", "native-parallax"])
@pytest.mark.parametrize("ausente", (*SVG_DEL_TEMA, *RECURSOS_DE_VOZ))
def test_no_se_entrega_la_gui_sin_recursos_de_tema_o_voz(tmp_path: Path, perfil: str, ausente: str) -> None:
    from scripts.verificar_entrega import verificar_perfil

    carpeta = _preparar(tmp_path, perfil, omitir=ausente)
    with pytest.raises(ValueError, match="ausentes"):
        verificar_perfil(carpeta, perfil, VERSION, COMMIT)


@pytest.mark.parametrize("perfil", ["base", "native-parallax"])
@pytest.mark.parametrize(
    "extra",
    [
        "sky_claw/app/gui/assets/ajeno.svg",
        "sky_claw/app/gui/assets/otro.SVG",
        "scripts/esquina.svg",
        "sky_claw/app/gui/assets/ajeno.ps1",
        "scripts/PrepararVoz.ps1",
    ],
)
def test_el_permiso_de_svg_y_powershell_es_solo_para_las_rutas_de_la_gui(
    tmp_path: Path, perfil: str, extra: str
) -> None:
    from scripts.verificar_entrega import verificar_perfil

    carpeta = _preparar(tmp_path, perfil, extra=extra)
    with pytest.raises(ValueError, match="Archivo ajeno") as error:
        verificar_perfil(carpeta, perfil, VERSION, COMMIT)
    assert extra in str(error.value)


@pytest.mark.parametrize("perfil", ["base", "native-parallax"])
def test_perfil_completo_con_la_huella_de_las_fuentes(tmp_path: Path, perfil: str) -> None:
    from scripts.verificar_entrega import verificar_perfil

    carpeta = _preparar(tmp_path, perfil)
    entrega = verificar_perfil(carpeta, perfil, VERSION, COMMIT)
    assert len(entrega) == 5
    assert entrega == {p.name: _sha(p.read_bytes()) for p in carpeta.iterdir()}


@pytest.mark.parametrize(
    "extra",
    [
        "tests/fixtures/a.esp",
        "docs/validation/Skyrim.esm",
        "sky_claw/pack.bsa",
        "sky_claw/resources/MO2.exe",
        "licenses/LOOT.dll",
        "scripts/apoyo.vmdk",
        "sky_claw/game/mod.esl",
        "scripts/aux.7z",
    ],
)
def test_no_se_adjuntan_juegos_binarios_ni_laboratorio_ni_en_fuentes(tmp_path: Path, extra: str) -> None:
    from scripts.verificar_entrega import verificar_perfil

    carpeta = _preparar(tmp_path, extra=extra)
    with pytest.raises(ValueError, match="fuente"):
        verificar_perfil(carpeta, "base", VERSION, COMMIT)


@pytest.mark.parametrize(
    "error", ["sin_zip", "sin_firma", "extra", "cambio_exe", "mezcla_sbom", "otro_commit", "otro_perfil", "version"]
)
def test_lote_incompleto_o_cruzado(tmp_path: Path, error: str) -> None:
    from scripts.verificar_entrega import verificar_perfil

    carpeta = _preparar(tmp_path)
    if error == "sin_zip":
        incompleta = tmp_path / "sin_zip"
        incompleta.mkdir()
        for f in carpeta.iterdir():
            if f.suffix != ".zip":
                (incompleta / f.name).write_bytes(f.read_bytes())
        carpeta = incompleta
    elif error == "sin_firma":
        next(carpeta.glob("*.bundle.json")).write_bytes(b"")
    elif error == "extra":
        (carpeta / "SkyClawWB315LL.exe").write_bytes(b"exe")
    elif error == "cambio_exe":
        (carpeta / "SkyClawApp.exe").write_bytes(b"otra compilacion")
    elif error == "mezcla_sbom":
        next(carpeta.glob("*spdx.json")).write_bytes(b"{}")
    with pytest.raises(ValueError):
        verificar_perfil(
            carpeta,
            "native-parallax" if error == "otro_perfil" else "base",
            "0.2.5" if error == "version" else VERSION,
            "b" * 40 if error == "otro_commit" else COMMIT,
        )


def test_borrador_exige_los_dos_perfiles_y_las_huellas_remotas_exactas(tmp_path: Path) -> None:
    from scripts.verificar_entrega import comprobar_borrador, verificar_lote

    for perfil in ("base", "native-parallax"):
        parte = tmp_path / ("origen-" + perfil)
        parte.mkdir()
        carpeta = _preparar(parte, perfil)
        (tmp_path / "release-files" / perfil).mkdir(parents=True)
        for f in carpeta.iterdir():
            (tmp_path / "release-files" / perfil / f.name).write_bytes(f.read_bytes())
    lote = verificar_lote(tmp_path / "release-files", VERSION, COMMIT)
    assert len(lote) == 10
    assets = [dict(name=f.name, size=f.stat().st_size, state="uploaded", digest="sha256:" + h) for f, h in lote.items()]
    recibido: dict[str, Any] = dict(id=42, draft=True, tag_name="v" + VERSION, assets=assets)
    comprobar_borrador(recibido, 42, VERSION, lote)
    for invalido in [
        {"draft": False},
        {"id": 41},
        {"tag_name": "v0.2.3"},
        {"assets": assets[:-1]},
        {"assets": [*assets, assets[0]]},
        {"assets": [*assets, {"name": "MO2.exe"}]},
        *[
            {"assets": [assets[0] | par, *assets[1:]]}
            for par in [{"digest": None}, {"digest": "sha256:" + "0" * 64}, {"size": 0}, {"state": "open"}]
        ],
    ]:
        with pytest.raises(ValueError):
            comprobar_borrador(recibido | invalido, 42, VERSION, lote)
