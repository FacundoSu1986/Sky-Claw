"""Ancla de la excepción SCA temporal de orjson en el job «Security Scan» de CI.

``orjson`` (transitiva de ``nicegui`` 3.x) tiene PYSEC-2026-4403/4405/4406 sin versión parcheada en
PyPI. CI los ignora en los ``pip-audit --strict`` del lock base y del extra native-parallax hasta el
2027-01-31; la condición de cierre es migrar a ``nicegui>=4.2`` + ``meteorjson``.

La propiedad que se ancla: *la excepción es UNA sola, con un único conjunto de IDs y una única fecha,
y TODO paso que la usa verifica su vencimiento*. Por eso los IDs y la fecha viven en el ``env`` del
job y los pasos solo los referencian; y por eso los pasos de ``pip-audit`` se ENUMERAN (igualdad
literal del conjunto de pasos), no se muestrean: un cuarto paso de ``pip-audit`` rompe el test hasta
que se decide si participa o no de la excepción.

PYSEC-2026-4404 queda fuera a propósito: aplica solo a ``orjson>=3.12.0``. El ancla sobre los tres
lockfiles garantiza que, si alguien sube ``orjson`` a 3.12+, esta suite falle en vez de dejar la
excepción cubriendo una versión con un aviso que nadie miró.

Cuando se retire la excepción (migración a meteorjson), este archivo se borra junto con ella.
"""

from __future__ import annotations

import copy
import re
import tomllib
from collections import Counter
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from packaging.version import Version

RAIZ = Path(__file__).resolve().parents[1]
WORKFLOW_CI = RAIZ / ".github" / "workflows" / "ci.yml"

IDS_EXCEPTUADOS = {"PYSEC-2026-4403", "PYSEC-2026-4405", "PYSEC-2026-4406"}
ID_EXCLUIDO_A_PROPOSITO = "PYSEC-2026-4404"
FECHA_VENCIMIENTO = "2027-01-31"
VAR_IDS = "ORJSON_SCA_IGNORE_VULNS"
VAR_FECHA = "ORJSON_SCA_EXPIRES"
TECHO_ORJSON = Version("3.12.0")

PASO_BASE = "Pip-audit (SCA — strict)"
PASO_EXTRA = "Pip-audit native-parallax extra (SCA — strict)"
PASO_BUILD = "Pip-audit build toolchain (SCA — strict)"

# Enumeración literal: cada paso de pip-audit del job, su lockfile y si usa la excepción de orjson.
PASOS_PIP_AUDIT = {
    PASO_BASE: ("requirements.lock", True),
    PASO_EXTRA: ("requirements-native-parallax.lock", True),
    PASO_BUILD: ("requirements-build.lock", False),
}

_ID_AVISO_RE = re.compile(r"\b(?:PYSEC-\d{4}-\d+|GHSA-[0-9a-z-]+|CVE-\d{4}-\d+)\b", re.IGNORECASE)
_FECHA_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
# invocación de pip-audit como comando (no su instalación con «pip install ... pip-audit»)
_INVOCA_PIP_AUDIT_RE = re.compile(r"(?m)^\s*pip-audit\s")
# La decisión de vencimiento se congela por igualdad literal: buscar fragmentos («-gt», «.Date») no detecta
# un operador invertido (-lt), un límite corrido (-ge vence un día antes) ni los operandos al revés. Vale
# mientras la fecha UTC (sin hora) sea <= ORJSON_SCA_EXPIRES: el 2027-01-31 pasa, el 2027-02-01 falla.
GUARDA_UTC = "if ((Get-Date).ToUniversalTime().Date -gt $vence) {"


def _workflow() -> dict[str, Any]:
    return cast(dict[str, Any], yaml.safe_load(WORKFLOW_CI.read_text(encoding="utf-8")))


def _violaciones(workflow: dict[str, Any]) -> list[str]:
    """Devuelve todas las violaciones de la excepción en un workflow ya parseado (vacía = conforme)."""
    errores: list[str] = []
    job = workflow["jobs"]["security"]
    env = job.get("env") or {}

    ids = set(str(env.get(VAR_IDS, "")).split())
    if ids != IDS_EXCEPTUADOS:
        errores.append(f"{VAR_IDS} del job security debe ser exactamente {sorted(IDS_EXCEPTUADOS)}: {sorted(ids)}")
    if ID_EXCLUIDO_A_PROPOSITO in ids:
        errores.append(f"{ID_EXCLUIDO_A_PROPOSITO} no se ignora: aplica solo a orjson>=3.12.0")
    if str(env.get(VAR_FECHA)) != FECHA_VENCIMIENTO:
        errores.append(f"{VAR_FECHA} del job security debe ser {FECHA_VENCIMIENTO}: {env.get(VAR_FECHA)!r}")

    # nombres únicos en TODO el job: un paso homónimo no puede quedar tapado por otro que sí cumple
    nombres = Counter(str(p["name"]) for p in job["steps"] if "name" in p)
    if duplicados := sorted(n for n, veces in nombres.items() if veces > 1):
        errores.append(f"pasos duplicados en el job security: {duplicados}")

    # lista, no dict: cada paso que invoca pip-audit se valida por separado aunque repita nombre
    pasos = [
        (str(p.get("name")), str(p.get("run", "")))
        for p in job["steps"]
        if _INVOCA_PIP_AUDIT_RE.search(str(p.get("run", "")))
    ]
    if sorted(n for n, _ in pasos) != sorted(PASOS_PIP_AUDIT):
        errores.append(
            f"pasos de pip-audit del job security: {sorted(n for n, _ in pasos)} != {sorted(PASOS_PIP_AUDIT)}"
        )

    for nombre, run in pasos:
        if nombre not in PASOS_PIP_AUDIT:
            continue
        lock, usa_excepcion = PASOS_PIP_AUDIT[nombre]
        if "--strict" not in run or f"-r {lock}" not in run:
            errores.append(f"{nombre}: debe correr pip-audit --strict sobre {lock}")
        # ningún ID literal en el paso: los IDs viven solo en el env del job
        if literales := _ID_AVISO_RE.findall(run):
            errores.append(f"{nombre}: IDs de avisos literales en el paso {literales}; van en {VAR_IDS}")
        if not usa_excepcion:
            if "--ignore-vuln" in run or VAR_IDS in run or VAR_FECHA in run:
                errores.append(f"{nombre}: no puede usar --ignore-vuln ni la excepción de orjson")
            continue
        if f"$env:{VAR_IDS}" not in run or "--ignore-vuln" not in run:
            errores.append(f"{nombre}: debe pasar los IDs de {VAR_IDS} como --ignore-vuln")
        # la guarda de vencimiento existe, lee la fecha del env, falla y corre ANTES de pip-audit
        guarda = run.find(f"$env:{VAR_FECHA}")
        invocacion = _INVOCA_PIP_AUDIT_RE.search(run)
        if guarda == -1 or "exit 1" not in run:
            errores.append(f"{nombre}: falta la guarda de vencimiento conectada a {VAR_FECHA}")
        elif invocacion is None or guarda > invocacion.start():
            errores.append(f"{nombre}: la guarda de vencimiento debe correr antes de pip-audit")
        lineas = [ln.strip() for ln in run.splitlines()]
        if lineas.count(GUARDA_UTC) != 1:
            errores.append(f"{nombre}: la guarda de vencimiento debe ser exactamente «{GUARDA_UTC}» (una vez)")
        elif invocacion is not None and run.find(GUARDA_UTC) > invocacion.start():
            errores.append(f"{nombre}: la guarda de vencimiento debe correr antes de pip-audit")
    return errores


def _bloque_del_job_security(texto: str) -> str:
    inicio = texto.index("\n  security:\n")
    siguiente = re.search(r"\n  [a-z][a-z0-9_-]*:\n", texto[inicio + 1 :])
    return texto[inicio : inicio + 1 + siguiente.start()] if siguiente else texto[inicio:]


def test_la_excepcion_de_orjson_es_una_sola_y_cubre_exactamente_los_pasos_enumerados() -> None:
    assert _violaciones(_workflow()) == []


def test_el_comentario_de_la_excepcion_declara_la_misma_fecha_y_el_cierre() -> None:
    """La fecha del comentario no puede quedar desfasada de la que aplica la guarda."""
    bloque = _bloque_del_job_security(WORKFLOW_CI.read_text(encoding="utf-8"))
    comentarios = [ln.strip() for ln in bloque.splitlines() if ln.strip().startswith("#")]
    con_vencimiento = [ln for ln in comentarios if "vence" in ln.lower()]

    assert con_vencimiento, "el comentario de la excepción no declara su vencimiento"
    for linea in con_vencimiento:
        assert FECHA_VENCIMIENTO in _FECHA_RE.findall(linea), f"vencimiento desfasado en: {linea}"
    texto_comentarios = "\n".join(comentarios)
    for requerido in ("3.11.8", "3.11.9", ID_EXCLUIDO_A_PROPOSITO, "nicegui>=4.2", "meteorjson"):
        assert requerido in texto_comentarios, f"el comentario de la excepción no menciona {requerido}"
    # el vencimiento anterior no sobrevive en ninguna parte del workflow
    assert "2026-12-24" not in WORKFLOW_CI.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("mutacion", "fragmento"),
    [
        ("agregar_4404", ID_EXCLUIDO_A_PROPOSITO),
        ("quitar_un_id", VAR_IDS),
        ("otra_fecha", VAR_FECHA),
        ("sin_guarda_en_el_extra", "guarda de vencimiento"),
        ("ignore_en_build", PASO_BUILD),
        ("id_literal_en_el_base", "literales"),
        ("paso_nuevo_de_pip_audit", "pasos de pip-audit"),
        ("operador_lt_en_el_base", "guarda de vencimiento debe ser exactamente"),
        ("operador_ge_en_el_extra", "guarda de vencimiento debe ser exactamente"),
        ("sin_date_en_el_base", "guarda de vencimiento debe ser exactamente"),
        ("operandos_invertidos_en_el_extra", "guarda de vencimiento debe ser exactamente"),
        ("paso_duplicado_sin_guarda", "pasos duplicados"),
    ],
)
def test_el_ancla_detecta_cada_desvio(mutacion: str, fragmento: str) -> None:
    """Sin estos casos el ancla podría pasar vacía (p. ej. si cambiara el nombre de un paso)."""
    workflow = copy.deepcopy(_workflow())
    job = workflow["jobs"]["security"]
    pasos = {p.get("name"): p for p in job["steps"]}
    if mutacion == "agregar_4404":
        job["env"][VAR_IDS] += f" {ID_EXCLUIDO_A_PROPOSITO}"
    elif mutacion == "quitar_un_id":
        job["env"][VAR_IDS] = "PYSEC-2026-4403 PYSEC-2026-4405"
    elif mutacion == "otra_fecha":
        job["env"][VAR_FECHA] = "2027-06-30"
    elif mutacion == "sin_guarda_en_el_extra":
        run = pasos[PASO_EXTRA]["run"]
        pasos[PASO_EXTRA]["run"] = "\n".join(ln for ln in run.splitlines() if VAR_FECHA not in ln)
    elif mutacion == "ignore_en_build":
        pasos[PASO_BUILD]["run"] += " --ignore-vuln PYSEC-2026-4403"
    elif mutacion == "id_literal_en_el_base":
        pasos[PASO_BASE]["run"] += "\npip-audit --strict -r requirements.lock --ignore-vuln GHSA-xxxx-yyyy-zzzz"
    elif mutacion == "paso_nuevo_de_pip_audit":
        job["steps"].append({"name": "Pip-audit otro lock", "run": "pip-audit --strict -r otro.lock"})
    elif mutacion == "operador_lt_en_el_base":
        pasos[PASO_BASE]["run"] = pasos[PASO_BASE]["run"].replace(".Date -gt $vence", ".Date -lt $vence")
    elif mutacion == "operador_ge_en_el_extra":
        pasos[PASO_EXTRA]["run"] = pasos[PASO_EXTRA]["run"].replace(".Date -gt $vence", ".Date -ge $vence")
    elif mutacion == "sin_date_en_el_base":
        pasos[PASO_BASE]["run"] = pasos[PASO_BASE]["run"].replace("ToUniversalTime().Date -gt", "ToUniversalTime() -gt")
    elif mutacion == "operandos_invertidos_en_el_extra":
        pasos[PASO_EXTRA]["run"] = pasos[PASO_EXTRA]["run"].replace(
            "((Get-Date).ToUniversalTime().Date -gt $vence)", "($vence -gt (Get-Date).ToUniversalTime().Date)"
        )
    elif mutacion == "paso_duplicado_sin_guarda":
        # un homónimo del paso base, sin guarda, ANTES del original: con un dict el válido lo tapaba
        sin_guarda = "\n".join(ln for ln in pasos[PASO_BASE]["run"].splitlines() if VAR_FECHA not in ln)
        indice = job["steps"].index(pasos[PASO_BASE])
        job["steps"].insert(indice, {"name": PASO_BASE, "run": sin_guarda})

    # toda mutación tiene que haber cambiado algo: un replace que no matchea pasaría vacío
    assert workflow != _workflow(), f"la mutación {mutacion} no modificó el workflow"

    errores = _violaciones(workflow)
    assert any(fragmento in e for e in errores), errores


def _orjson_en_requirements(nombre: str) -> list[Version]:
    texto = (RAIZ / nombre).read_text(encoding="utf-8")
    return [Version(v) for v in re.findall(r"(?m)^orjson==([^\s\\]+)", texto)]


def _orjson_en_uv_lock() -> list[Version]:
    with (RAIZ / "uv.lock").open("rb") as archivo:
        datos = tomllib.load(archivo)
    return [Version(p["version"]) for p in datos.get("package", []) if p.get("name") == "orjson"]


@pytest.mark.parametrize("lock", ["uv.lock", "requirements.lock", "requirements-native-parallax.lock"])
def test_orjson_queda_debajo_de_la_rama_que_trae_pysec_2026_4404(lock: str) -> None:
    """Subir orjson a 3.12+ mete PYSEC-2026-4404, que la excepción NO cubre: hay que decidirlo aparte."""
    versiones = _orjson_en_uv_lock() if lock == "uv.lock" else _orjson_en_requirements(lock)

    # guarda contra el pase vacío: si orjson desaparece del lock (migración a meteorjson), la excepción y
    # esta ancla se retiran juntas en vez de quedar una excepción que ya no cubre nada
    assert versiones, f"{lock} no resuelve orjson: retirar la excepción SCA de ci.yml y esta ancla"
    for version in versiones:
        assert version < TECHO_ORJSON, f"{lock} resuelve orjson {version} >= {TECHO_ORJSON} (PYSEC-2026-4404)"
