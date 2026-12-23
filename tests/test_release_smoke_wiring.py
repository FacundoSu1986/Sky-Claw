"""Ancla los smokes a cada workflow que produce o publica el ejecutable."""

from __future__ import annotations

import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[1]
DIRECTORIO_WORKFLOWS = RAIZ / ".github" / "workflows"
COMANDO_SMOKE = "python scripts/smoke_frozen_executable.py dist/SkyClawApp.exe"
PRODUCTORES_ESPERADOS = {
    ("ci.yml", "build"),
    ("release.yml", "build-profile"),
}
#: Construyen el ejecutable para MEDIRLO (laboratorio de Job Objects) y no lo publican. No son una
#: exención escrita: ``test_los_productores_sin_publicacion_no_publican_el_ejecutable`` verifica que
#: no pueden publicarlo (token de solo lectura, ningún artefacto con ``dist``, ningún paso de
#: firma/SBOM/release).
PRODUCTORES_SIN_PUBLICACION = {
    ("vfs-supervision-sandbox.yml", "sandbox"),
}
#: Rutas que esos productores pueden subir como artefacto: únicamente los resultados de las mediciones.
RUTAS_DE_ARTEFACTO_PERMITIDAS = frozenset({"sandbox_min/resultados*.json", "sandbox_min/pytest.txt"})
#: Registro del SHA-256 del ejecutable recién construido (``scripts/registrar_sha256_ejecutable.py``).
COMANDO_REGISTRO = re.compile(
    r"python scripts/registrar_sha256_ejecutable\.py registrar dist/SkyClawApp\.exe(?: --json (?P<json>\S+))?"
)
COMANDO_VERIFICACION = re.compile(
    r"python scripts/registrar_sha256_ejecutable\.py verificar (?P<json>\S+) dist/SkyClawApp\.exe"
)
#: Productores donde el ejecutable lo usan muchos pasos a lo largo de la corrida: ahí el hash se vuelve a
#: verificar al final, para que «el ejecutable que se probó» y «el que se hasheó» sean el mismo archivo.
PRODUCTORES_CON_VERIFICACION = {
    ("vfs-supervision-sandbox.yml", "sandbox"),
}


def _cargar_workflows() -> dict[str, dict[str, Any]]:
    rutas = sorted(ruta for patron in ("*.yml", "*.yaml") for ruta in DIRECTORIO_WORKFLOWS.glob(patron))
    return {ruta.name: yaml.safe_load(ruta.read_text(encoding="utf-8")) for ruta in rutas}


def _productores_de_ejecutable(workflows: dict[str, dict[str, Any]]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    productores: dict[tuple[str, str], list[dict[str, Any]]] = {}
    patron_build = re.compile(
        r"(?:^|\s)(?:pyinstaller\s+sky_claw\.spec|python\s+scripts/build_controlado\.py)(?:\s|$)",
        re.IGNORECASE,
    )
    for nombre_workflow, workflow in workflows.items():
        for nombre_job, job in workflow.get("jobs", {}).items():
            steps = job.get("steps", [])
            if any(patron_build.search(step.get("run", "")) for step in steps):
                productores[(nombre_workflow, nombre_job)] = steps
    return productores


def _indice_unico(steps: list[dict[str, Any]], predicado: Any, descripcion: str) -> int:
    indices = [indice for indice, step in enumerate(steps) if predicado(step)]
    assert len(indices) == 1, f"se esperaba exactamente un step {descripcion}; encontrados: {indices}"
    return indices[0]


@pytest.mark.parametrize("workflow, job", sorted(PRODUCTORES_ESPERADOS | PRODUCTORES_SIN_PUBLICACION))
def test_el_checkout_del_productor_conserva_el_historial_para_versioninfo(workflow: str, job: str) -> None:
    """Sin la etiqueta alcanzable, hatch-vcs puede producir 0.1.dev1 y la spec rechaza VERSIONINFO."""
    pasos = _productores_de_ejecutable(_cargar_workflows())[workflow, job]
    indice = _indice_unico(
        pasos,
        lambda paso: paso.get("uses", "").startswith("actions/checkout@"),
        f"de checkout en {workflow}/{job}",
    )
    profundidad = pasos[indice].get("with", {}).get("fetch-depth")
    assert str(profundidad) == "0", f"{workflow}/{job} necesita el historial completo"


def test_todos_y_solo_los_workflows_productores_smokean_antes_de_publicar() -> None:
    workflows = _cargar_workflows()
    productores = _productores_de_ejecutable(workflows)

    assert set(productores) == PRODUCTORES_ESPERADOS | PRODUCTORES_SIN_PUBLICACION
    for nombre_workflow, nombre_job in sorted(PRODUCTORES_ESPERADOS):
        steps = productores[(nombre_workflow, nombre_job)]
        if nombre_workflow == "ci.yml":
            build_index = _indice_unico(
                steps,
                lambda step: "pyinstaller sky_claw.spec" in step.get("run", "").lower(),
                "de construcción PyInstaller",
            )
            smoke_index = _indice_unico(
                steps,
                lambda step: step.get("run") == COMANDO_SMOKE,
                "de smoke del ejecutable congelado",
            )
            assert build_index < smoke_index, f"{nombre_workflow} debe smoke-testear después de construir"
            assert workflows[nombre_workflow]["jobs"][nombre_job]["runs-on"] == "windows-latest"
            publish_index = _indice_unico(
                steps,
                lambda step: step.get("uses", "").startswith("actions/upload-artifact@"),
                "de publicación del artefacto de CI",
            )
            assert steps[build_index].get("id") == "build_executable"
            assert steps[smoke_index].get("id") == "smoke_frozen_executable"
            assert smoke_index < publish_index, f"{nombre_workflow} publica antes de validar el ejecutable"
        else:
            # PR-LIC-07: release.yml delega build + SHA-256 + smoke + inventario + SBOM a build_controlado.py
            assert workflows[nombre_workflow]["jobs"][nombre_job]["runs-on"] == "windows-latest"
            build_index = _indice_unico(
                steps,
                lambda step: "scripts/build_controlado.py" in step.get("run", ""),
                "de build controlado (incluye smoke, SHA-256, inventario y SBOM)",
            )
            gate_index = _indice_unico(
                steps,
                lambda step: step.get("name") == "Enforce technical and legal release gate",
                "de gate técnico y legal de release",
            )
            pack_index = _indice_unico(
                steps,
                lambda step: "scripts/empaquetar_fuentes_copyleft.py pack" in step.get("run", ""),
                "de empaquetado de fuentes copyleft",
            )
            signing_index = _indice_unico(
                steps,
                lambda step: step.get("name") == "Sign release artifacts",
                "de firma",
            )
            upload_index = _indice_unico(
                steps,
                lambda step: step.get("uses", "").startswith("actions/upload-artifact@"),
                "de staging hacia el job publish",
            )
            assert build_index < gate_index < pack_index < signing_index < upload_index


def test_release_conserva_receta_controlada_y_firma_cosign_pr_lic_07() -> None:
    """PR-LIC-07: release.yml reactivado exige build_controlado, copyleft zip, firma Cosign y publish solo en tags v*."""
    release = _cargar_workflows()["release.yml"]
    on_cfg = release.get("on", release.get(True, {}))
    assert "v*" in on_cfg["push"]["tags"]
    assert "workflow_dispatch" in on_cfg

    build_job = release["jobs"]["build-profile"]
    assert build_job.get("if") != "${{ false }}"
    assert build_job["strategy"]["matrix"]["profile"] == ["base", "native-parallax"]
    steps = build_job["steps"]
    autocrlf_idx = _indice_unico(
        steps,
        lambda step: "core.autocrlf false" in step.get("run", ""),
        "de preservación LF antes de checkout en Windows",
    )
    checkout_idx = _indice_unico(
        steps,
        lambda step: step.get("uses", "").startswith("actions/checkout@"),
        "de checkout en release.yml",
    )
    assert autocrlf_idx < checkout_idx
    signing_step = _indice_unico(steps, lambda step: step.get("name") == "Sign release artifacts", "de firma")
    sign_run = steps[signing_step]["run"]
    assert "cosign sign-blob $exePath" in sign_run
    assert "cosign sign-blob $zipPath" in sign_run

    publish_job = release["jobs"]["publish"]
    assert publish_job["needs"] == "build-profile"
    publish_if = str(publish_job["if"])
    assert "github.event_name == 'push'" in publish_if
    assert "refs/tags/v" in publish_if
    _indice_unico(
        publish_job["steps"],
        lambda step: step.get("name") == "Create GitHub Release",
        "de publicación de release",
    )


def test_release_gate_ejecuta_y_exige_veredicto_tecnico_y_legal_en_verde(tmp_path: Path) -> None:
    """Ancla el contenido y la ejecución real del paso `Enforce technical and legal release gate`."""
    release = _cargar_workflows()["release.yml"]
    steps = release["jobs"]["build-profile"]["steps"]
    gate_idx = _indice_unico(
        steps,
        lambda step: step.get("name") == "Enforce technical and legal release gate",
        "de gate técnico y legal de release",
    )
    gate_run = str(steps[gate_idx]["run"])
    m = re.search(r'python -c "(?P<code>.*?)"\s+\$manifestPath', gate_run, re.DOTALL)
    assert m is not None, 'El gate de release.yml debe invocar `python -c "..." $manifestPath`'
    codigo_python = m.group("code")

    for clave in (
        "technical_build_valid",
        "certifiable_controlled_build",
        "legal_gate_passed",
        "legal_blockers",
        "technical_blockers",
    ):
        assert clave in codigo_python, f"El gate de release.yml debe verificar {clave}"

    manifiesto_ok = {
        "profile": "base",
        "verdict": {
            "technical_build_valid": True,
            "certifiable_controlled_build": True,
            "legal_gate_passed": True,
            "legal_blockers": [],
            "technical_blockers": [],
        },
    }
    ruta_ok = tmp_path / "ok_manifest.json"
    ruta_ok.write_text(json.dumps(manifiesto_ok), encoding="utf-8")
    proc_ok = subprocess.run([sys.executable, "-c", codigo_python, str(ruta_ok)], capture_output=True, text=True)
    assert proc_ok.returncode == 0, proc_ok.stderr

    for caso, mutacion in (
        ("legal_gate_false", {"legal_gate_passed": False}),
        ("legal_blockers_no_vacio", {"legal_blockers": ["license_uncertainty"]}),
        ("technical_blockers_no_vacio", {"technical_blockers": ["smoke_failed"]}),
        ("certifiable_false", {"certifiable_controlled_build": False}),
        ("technical_build_invalid", {"technical_build_valid": False}),
    ):
        manifiesto_bad = {
            "profile": "base",
            "verdict": {**manifiesto_ok["verdict"], **mutacion},
        }
        ruta_bad = tmp_path / f"{caso}.json"
        ruta_bad.write_text(json.dumps(manifiesto_bad), encoding="utf-8")
        proc_bad = subprocess.run([sys.executable, "-c", codigo_python, str(ruta_bad)], capture_output=True, text=True)
        assert proc_bad.returncode != 0, f"El gate aceptó indebidamente el caso {caso}"


def test_ci_build_suspende_publicacion_de_ejecutable_en_todos_los_eventos_b15() -> None:
    """PR-LIC-03B (B15): mientras persistan los bloqueos jurídicos, ci.yml construye, hashea y
    smokea SkyClawApp.exe, pero suspende explícitamente su publicación como artefacto de Actions
    en TODOS los eventos (pull_request, push, schedule, workflow_dispatch). Reactivar corresponde
    a PR-LIC-04 con aprobación explícita del propietario.
    """
    ci = _cargar_workflows()["ci.yml"]
    build_steps = ci["jobs"]["build"]["steps"]
    upload_idx = _indice_unico(
        build_steps,
        lambda step: step.get("uses", "").startswith("actions/upload-artifact@"),
        "de publicación suspendida del ejecutable en ci.yml",
    )
    upload_step = build_steps[upload_idx]
    assert upload_step.get("if") == "${{ false }}", (
        "El paso de upload-artifact de SkyClawApp.exe en ci.yml debe permanecer suspendido "
        "con `if: ${{ false }}` en todos los eventos hasta PR-LIC-04 (B15)"
    )
    assert str(upload_step.get("with", {}).get("path", "")).strip() == "dist/SkyClawApp.exe"
    # Ningún otro paso de upload-artifact en ci.yml puede subir el ejecutable, directorios como `dist` o `.`
    # ni comodines arbitrarios: se congela por allowlist exacta (B15).
    rutas_permitidas_otros_jobs = frozenset({"shard-out/", "coverage.xml"})
    for job_name, job in ci.get("jobs", {}).items():
        if job_name == "build":
            continue
        for step in job.get("steps", []):
            if str(step.get("uses", "")).startswith("actions/upload-artifact@"):
                rutas = {linea.strip() for linea in str(step.get("with", {}).get("path", "")).splitlines()}
                rutas.discard("")
                assert rutas and rutas <= rutas_permitidas_otros_jobs, (job_name, sorted(rutas))


def test_los_productores_sin_publicacion_no_publican_el_ejecutable() -> None:
    """Un productor fuera de ``PRODUCTORES_ESPERADOS`` solo es admisible si NO puede publicar."""
    workflows = _cargar_workflows()
    productores = _productores_de_ejecutable(workflows)
    patron_publicacion = re.compile(r"\b(?:sign|sbom|release|cosign|attest|publish)\b", re.IGNORECASE)

    for nombre_workflow, nombre_job in sorted(PRODUCTORES_SIN_PUBLICACION):
        workflow = workflows[nombre_workflow]
        steps = productores[(nombre_workflow, nombre_job)]

        # El token no puede escribir en el repo ni en releases.
        assert workflow.get("permissions") == {"contents": "read"}, nombre_workflow
        assert "permissions" not in workflow["jobs"][nombre_job], nombre_workflow
        for step in steps:
            # Ningún paso de firma, SBOM ni release (ni por nombre ni por acción ni por comando).
            for campo in (step.get("name", ""), step.get("uses", ""), step.get("run", "")):
                assert patron_publicacion.search(campo) is None, (nombre_workflow, campo)
            # Los artefactos subidos son SOLO los resultados del laboratorio (allowlist, no una búsqueda de
            # subcadena: ``path: .`` subiría ``dist/SkyClawApp.exe`` sin pasar por el smoke).
            if step.get("uses", "").startswith("actions/upload-artifact@"):
                rutas = {linea.strip() for linea in str(step.get("with", {}).get("path", "")).splitlines()}
                rutas.discard("")
                assert rutas and rutas <= RUTAS_DE_ARTEFACTO_PERMITIDAS, (nombre_workflow, sorted(rutas))


#: Las ÚNICAS condiciones completas que hacen correr un paso también cuando uno anterior falló (o, con
#: ``always()``, hasta si cancelaron el job). Una subcadena no alcanza: ``cancelled()`` solo es verdadero si
#: cancelaron, y ``success() && !cancelled()`` exige que todo lo anterior haya salido bien.
_CONDICIONES_QUE_CORREN_TRAS_UN_FALLO = frozenset({"!cancelled()", "always()"})


def _corre_tras_un_fallo(condicion: str) -> bool:
    """``True`` si ``condicion`` es exactamente ``!cancelled()`` o ``always()``, con o sin ``${{ }}`` ni espacios."""
    sin_espacios = re.sub(r"\s+", "", condicion)
    if sin_espacios.startswith("${{") and sin_espacios.endswith("}}"):
        sin_espacios = sin_espacios[3:-2]
    return sin_espacios in _CONDICIONES_QUE_CORREN_TRAS_UN_FALLO


def _usos_del_ejecutable(steps: list[dict[str, Any]], desde: int, excluidos: set[int]) -> list[int]:
    """Índices (posteriores a ``desde``) de los pasos que mencionan al ejecutable en cualquier campo."""
    return [
        indice
        for indice, step in enumerate(steps)
        if indice > desde and indice not in excluidos and "SkyClawApp.exe" in repr(step)
    ]


def test_todo_productor_registra_el_sha256_del_ejecutable_antes_de_usarlo() -> None:
    """Enumera a TODOS los productores (no una lista a mano): un productor nuevo rompe el ancla hasta registrar el hash."""
    productores = _productores_de_ejecutable(_cargar_workflows())

    assert set(productores) == PRODUCTORES_ESPERADOS | PRODUCTORES_SIN_PUBLICACION
    for (nombre_workflow, _nombre_job), steps in sorted(productores.items()):
        if any("scripts/build_controlado.py" in step.get("run", "") for step in steps):
            # build_controlado.py registra el SHA-256 inmediatamente tras PyInstaller y antes del smoke/SBOM
            continue
        build_index = _indice_unico(
            steps,
            lambda step: "pyinstaller sky_claw.spec" in step.get("run", "").lower(),
            "de construcción PyInstaller",
        )
        registro_index = _indice_unico(
            steps,
            lambda step: COMANDO_REGISTRO.fullmatch(step.get("run", "").strip()) is not None,
            f"de registro del SHA-256 del ejecutable ({nombre_workflow})",
        )
        assert build_index < registro_index, f"{nombre_workflow}: el hash se registra después de construir"
        # Ningún paso usa el ejecutable entre que se construye y que se hashea (smoke, firma, subida, pruebas).
        previos = [
            indice for indice in _usos_del_ejecutable(steps, build_index, {registro_index}) if indice < registro_index
        ]
        assert previos == [], f"{nombre_workflow}: pasos que usan el ejecutable antes de hashearlo: {previos}"


def test_el_registro_del_laboratorio_se_sube_como_artefacto_de_resultados() -> None:
    """El hash que no queda guardado no es evidencia: su ruta debe caer en la lista de artefactos permitidos."""
    productores = _productores_de_ejecutable(_cargar_workflows())

    for clave in sorted(PRODUCTORES_CON_VERIFICACION):
        steps = productores[clave]
        registro = next(
            coincidencia
            for step in steps
            if (coincidencia := COMANDO_REGISTRO.fullmatch(step.get("run", "").strip())) is not None
        )
        ruta = registro.group("json")
        assert ruta is not None, f"{clave}: el registro del laboratorio debe guardar su JSON (--json)"
        assert any(fnmatch.fnmatch(ruta, patron) for patron in RUTAS_DE_ARTEFACTO_PERMITIDAS), (clave, ruta)


def test_el_laboratorio_vuelve_a_verificar_el_hash_despues_del_ultimo_uso_del_ejecutable() -> None:
    productores = _productores_de_ejecutable(_cargar_workflows())

    for clave in sorted(PRODUCTORES_CON_VERIFICACION):
        steps = productores[clave]
        registro_index = _indice_unico(
            steps,
            lambda step: COMANDO_REGISTRO.fullmatch(step.get("run", "").strip()) is not None,
            "de registro",
        )
        verificacion_index = _indice_unico(
            steps,
            lambda step: COMANDO_VERIFICACION.fullmatch(step.get("run", "").strip()) is not None,
            "de verificación del SHA-256",
        )
        usos = _usos_del_ejecutable(steps, registro_index, {verificacion_index})
        assert usos, f"{clave}: el laboratorio debería usar el ejecutable entre el registro y la verificación"
        assert verificacion_index > max(usos), f"{clave}: se verifica antes del último uso del ejecutable"
        # Debe correr también cuando un paso previo falló: es justo cuando más importa saber qué se probó.
        condicion = str(steps[verificacion_index].get("if", ""))
        assert _corre_tras_un_fallo(condicion), (clave, condicion)


# ---------------------------------------------------------------------------
# La condición «corre también tras un fallo» se compara EXACTA, no por subcadena (review CodeRabbit, #888)
# ---------------------------------------------------------------------------

CONDICIONES_QUE_CORREN_TRAS_UN_FALLO = [
    "!cancelled()",
    "${{ !cancelled() }}",
    "${{!cancelled()}}",
    "  ${{   !  cancelled( )  }}  ",
    "always()",
    "${{ always() }}",
]
#: Las que una comparación por subcadena (``"cancelled()" in condicion``) dejaría pasar y que SALTEAN el paso
#: cuando un paso previo falla: ``cancelled()`` solo es verdadero si cancelaron el job, y ``success() && ...``
#: exige que todo lo anterior haya salido bien.
CONDICIONES_QUE_SALTEAN_EL_PASO_TRAS_UN_FALLO = [
    "",
    "cancelled()",
    "${{ cancelled() }}",
    "${{ success() && !cancelled() }}",
    "${{ success() }}",
    "${{ !cancelled() && success() }}",
    "${{ always() && success() }}",
    "${{ failure() }}",
]


def test_la_condicion_tras_un_fallo_se_compara_exacta_y_no_por_subcadena() -> None:
    for condicion in CONDICIONES_QUE_CORREN_TRAS_UN_FALLO:
        assert _corre_tras_un_fallo(condicion), condicion
    for condicion in CONDICIONES_QUE_SALTEAN_EL_PASO_TRAS_UN_FALLO:
        assert not _corre_tras_un_fallo(condicion), condicion
