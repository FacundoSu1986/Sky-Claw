"""Ancla de invariante de workflows de Qodo / PR-Agent.

Por qué existe:
Verifica todas las invocaciones de PR-Agent en .github/workflows/:
versión del runner, recetas de routing OpenRouter, bloqueo de repositorios
privados y correspondencia con la lista de modelos aprobados.

Cualquier invocación nueva (incluso con variantes de mayúsculas/minúsculas),
cualquier step duplicado dentro del mismo job, cualquier omisión del gate
de repositorio público o cualquier divergencia en claves/modelos romperá
este test de forma determinista.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[1]
WORKFLOWS_DIR = RAIZ / ".github" / "workflows"
POLICY_FILE = RAIZ / ".github" / "AI_REVIEW_DATA_POLICY.md"
PR_AGENT_TOML = RAIZ / ".pr_agent.toml"

# El paquete y su extra de GitHub se instalan antes de ejecutar el runner nativo.
INSTALACION_PR_AGENT = 'python -m pip install "pr-agent[github]==0.51.0"'
RUNNER_PR_AGENT = "python -m pr_agent.servers.github_action_runner"
ACCION_PR_AGENT_ANTERIOR = "codium-ai/pr-agent"

MODELO_PRINCIPAL = "openrouter/~z-ai/glm-latest:free"
MODELO_LIGERO = "openrouter/google/gemma-4-26b-a4b-it:free"
FALLBACKS_ESPERADOS = [
    "openrouter/google/gemma-4-31b-it:free",
    MODELO_LIGERO,
    "openrouter/~recursive/flint-latest:free",
    "openrouter/openrouter/free",
]

ROUTING_ESPERADO = {
    "OPENROUTER_API_KEY": "${{ secrets.OPENROUTER_API_KEY }}",
    "OPENROUTER__KEY": "${{ secrets.OPENROUTER_API_KEY }}",
    "CONFIG__MODEL": MODELO_PRINCIPAL,
    "CONFIG__MODEL_REASONING": MODELO_PRINCIPAL,
    "CONFIG__MODEL_WEAK": MODELO_LIGERO,
    "CONFIG__CUSTOM_MODEL_MAX_TOKENS": "32000",
    "CONFIG__MAX_MODEL_TOKENS": "32000",
    "CONFIG__NUM_RETRIES": "0",
    "CONFIG__RETRY_SAME_MODEL_ON_TIMEOUT": "false",
    "LITELLM__DROP_PARAMS": "true",
}

INVOCACIONES_ESPERADAS = {
    ("qodo-merge-adversarial.yml", "auto-review"),
    ("qodo-merge-adversarial.yml", "comment-command"),
    ("qodo-regression-test-oracle.yml", "regression-test-oracle"),
}


def descubrir_invocaciones_qodo(
    workflows_dir: Path | None = None,
) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Enumera las invocaciones del runner de PR-Agent y de la acción Docker anterior."""
    directorio = workflows_dir or WORKFLOWS_DIR
    invocaciones: dict[tuple[str, str], list[dict[str, Any]]] = {}

    archivos_workflow = sorted(list(directorio.glob("*.yml")) + list(directorio.glob("*.yaml")))

    for archivo in archivos_workflow:
        contenido = archivo.read_text(encoding="utf-8")
        data = yaml.safe_load(contenido)
        if not isinstance(data, dict):
            continue

        triggers_raw = data.get("on") if "on" in data else data.get(True, {})
        if isinstance(triggers_raw, str):
            triggers = {triggers_raw}
        elif isinstance(triggers_raw, (list, dict)):
            triggers = {str(t) for t in triggers_raw}
        else:
            triggers = set()

        jobs = data.get("jobs", {})
        if not isinstance(jobs, dict):
            continue

        for job_id, job_data in jobs.items():
            if not isinstance(job_data, dict):
                continue
            steps = job_data.get("steps", [])
            if not isinstance(steps, list):
                continue

            job_if = str(job_data.get("if", "")).strip()

            for index, step in enumerate(steps):
                if not isinstance(step, dict):
                    continue
                uses = str(step.get("uses", "")).strip()
                action_repo = uses.partition("@")[0].casefold()
                run = str(step.get("run", "")).strip()
                if RUNNER_PR_AGENT.removeprefix("python -m ") in run or action_repo == ACCION_PR_AGENT_ANTERIOR:
                    clave = (archivo.name, job_id)
                    invocaciones.setdefault(clave, []).append(
                        {
                            "run": run,
                            "pasos_previos": steps[:index],
                            "job_if": job_if,
                            "workflow_triggers": triggers,
                            "env": step.get("env", {}) or {},
                        }
                    )

    return invocaciones


def obtener_modelos_aprobados_politica(policy_path: Path | None = None) -> set[str]:
    """Extrae el conjunto de modelos aprobados delimitados en AI_REVIEW_DATA_POLICY.md."""
    archivo = policy_path or POLICY_FILE
    contenido = archivo.read_text(encoding="utf-8")

    patron_seccion = r"<!--\s*approved-models:start\s*-->(.*?)<!--\s*approved-models:end\s*-->"
    coincidencia = re.search(patron_seccion, contenido, re.DOTALL)
    assert coincidencia is not None, (
        f"No se encontró el bloque delimitado <!-- approved-models:start --> ... "
        f"<!-- approved-models:end --> en {archivo.name}"
    )

    bloque = coincidencia.group(1)
    # Extraer todos los identificadores de modelos encerrados en backticks con prefijo openrouter/
    modelos = set(re.findall(r"`(openrouter/[^`]+)`", bloque))
    assert len(modelos) > 0, f"No se extrajo ningún modelo aprobado del bloque en {archivo.name}"
    return modelos


def test_conjunto_de_invocaciones_qodo_es_exacto() -> None:
    """Verifica que el conjunto de jobs coincida exactamente y que cada uno tenga exactamente una invocación."""
    descubiertas = descubrir_invocaciones_qodo()
    conjunto_descubierto = set(descubiertas.keys())
    conjunto_esperado = INVOCACIONES_ESPERADAS

    assert conjunto_descubierto == conjunto_esperado, (
        f"Invocaciones de Qodo divergentes. "
        f"Faltantes: {conjunto_esperado - conjunto_descubierto}, "
        f"Inesperadas: {conjunto_descubierto - conjunto_esperado}"
    )

    # Verificar que CADA job contenga EXACTAMENTE UNA invocación (evita duplicados o sobrescritura silenciosa)
    for (archivo, job_id), steps in descubiertas.items():
        assert len(steps) == 1, (
            f"El job {archivo} / {job_id} contiene {len(steps)} invocaciones de PR-Agent; se esperaba exactamente 1."
        )


def test_gate_repositorio_publico_en_todos_los_jobs() -> None:
    """Verifica que cada job que invoque Qodo tenga el gate explícito fail-closed github.event.repository.private == false."""
    descubiertas = descubrir_invocaciones_qodo()

    for (archivo, job_id), steps in descubiertas.items():
        for idx, step_metadata in enumerate(steps):
            job_if = step_metadata.get("job_if", "")
            assert "github.event.repository.private == false" in job_if, (
                f"El job {archivo} / {job_id} (step {idx}) no incluye la condición fail-closed "
                f"'github.event.repository.private == false' en su cláusula if.\n"
                f"Cláusula if actual: {job_if!r}"
            )


def test_runtime_de_qodo_usa_version_fijada_sin_docker() -> None:
    """Verifica que cada job instale la versión fijada antes de invocar el runner."""
    for clave, steps in descubrir_invocaciones_qodo().items():
        for step in steps:
            assert step["run"] == RUNNER_PR_AGENT, clave
            instalaciones = [previo.get("run") for previo in step["pasos_previos"]]
            assert instalaciones.count(INSTALACION_PR_AGENT) == 1, clave


def test_receta_routing_openrouter_por_invocacion() -> None:
    """Verifica la receta y el orden de fallbacks de todas las invocaciones."""
    descubiertas = descubrir_invocaciones_qodo()
    for clave in INVOCACIONES_ESPERADAS:
        env = descubiertas[clave][0]["env"]
        assert {clave_env: env.get(clave_env) for clave_env in ROUTING_ESPERADO} == ROUTING_ESPERADO, clave
        assert json.loads(env["CONFIG__FALLBACK_MODELS"]) == FALLBACKS_ESPERADOS, clave
        # Un tope común de salida dejó a Flint y al router sin texto para el review.
        assert "OPENROUTER__MAX_TOKENS" not in env, clave

    config = tomllib.loads(PR_AGENT_TOML.read_text(encoding="utf-8"))["config"]
    assert config["model"] == config["model_reasoning"] == MODELO_PRINCIPAL
    assert config["model_weak"] == MODELO_LIGERO
    assert config["fallback_models"] == FALLBACKS_ESPERADOS
    assert config["custom_model_max_tokens"] == config["max_model_tokens"] == 32000


def test_modelos_configurados_coinciden_con_allowlist_de_politica() -> None:
    """Verifica que todos los modelos configurados coincidan con la allowlist."""
    modelos_configurados: set[str] = set()
    for steps in descubrir_invocaciones_qodo().values():
        for step in steps:
            env = step["env"]
            modelos_configurados.update(
                env[key] for key in ("CONFIG__MODEL", "CONFIG__MODEL_REASONING", "CONFIG__MODEL_WEAK")
            )
            modelos_configurados.update(json.loads(env["CONFIG__FALLBACK_MODELS"]))

    assert modelos_configurados == obtener_modelos_aprobados_politica()


def test_gate_dependabot_en_jobs_automaticos_pull_request() -> None:
    """Verifica que TODA invocación automática de PR-Agent en pull_request excluya a dependabot[bot].

    Deriva dinámicamente todas las invocaciones descubiertas: si el workflow se activa
    por pull_request y el job no es un handler exclusivo de issue_comment (como comment-command),
    debe incluir explícitamente 'github.event.pull_request.user.login != \\'dependabot[bot]\\''
    en su cláusula if.
    """
    descubiertas = descubrir_invocaciones_qodo()
    assert len(descubiertas) > 0, "No se descubrió ninguna invocación de Qodo/PR-Agent"

    jobs_automaticos_evaluados = 0
    for (archivo_nombre, job_id), steps in descubiertas.items():
        for idx, step_metadata in enumerate(steps):
            triggers = step_metadata.get("workflow_triggers", set())
            job_if = step_metadata.get("job_if", "")

            # Si el workflow no se activa por pull_request, no es un flujo de PR automático
            if "pull_request" not in triggers and "pull_request_target" not in triggers:
                continue

            # comment-command es un disparador manual interactivo vía issue_comment
            # (requiere comentario explícito de OWNER/MEMBER/COLLABORATOR y no sufre de falta de secrets de Dependabot)
            if (
                "issue_comment" in job_if
                or "github.event.comment" in job_if
                or "github.event_name == 'issue_comment'" in job_if
            ):
                continue

            # Cualquier otro job que se ejecute bajo pull_request es automático y requiere el gate de Dependabot
            jobs_automaticos_evaluados += 1
            assert "github.event.pull_request.user.login != 'dependabot[bot]'" in job_if, (
                f"El job {archivo_nombre} / {job_id} (step {idx}) es una invocación automática bajo pull_request "
                f"pero no incluye 'github.event.pull_request.user.login != \\'dependabot[bot]\\'' en su cláusula if.\n"
                f"Cláusula if actual: {job_if!r}"
            )

    # Ancla de integridad: asegurar que se evaluaron al menos las invocaciones automáticas esperadas
    assert jobs_automaticos_evaluados >= 2, (
        f"Se esperaban al menos 2 jobs automáticos bajo pull_request; se evaluaron {jobs_automaticos_evaluados}."
    )


# Claves/secciones que pr-agent v0.50.0 convirtió en host-only o retiró en `.pr_agent.toml` raíz
# (la Action las descarta con warning o son no-op). Si se necesitan, van en `env:` del workflow.
CLAVES_PROHIBIDAS_EN_PR_AGENT_TOML: dict[str, set[str]] = {
    "github": {
        "ratelimit_retries",
        "api_retries",
        "seconds_between_requests",
        "seconds_between_writes",
        "agent_login",
        "deployment_type",
        "polling_repositories",
    },
    "config": {
        "num_retries",
        "enable_custom_labels",
        "enable_auto_approval",
        "extra_config_url",
        "system_instructions",
        "global_settings_repo",
    },
    "pr_code_suggestions": {
        "max_number_of_calls",
        "approve_pr_on_self_review",
        "fold_suggestions_on_self_review",
    },
}
SECCIONES_PROHIBIDAS_EN_PR_AGENT_TOML: set[str] = {"custom_labels"}


def _auditar_pr_agent_toml(toml_path: Path) -> None:
    data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    claves_raiz = {k.lower(): k for k in data}

    secciones_invalidas = SECCIONES_PROHIBIDAS_EN_PR_AGENT_TOML & set(claves_raiz)
    assert not secciones_invalidas, (
        f"{toml_path.name} contiene secciones host-only en pr-agent v0.50.0: {sorted(secciones_invalidas)}"
    )

    for seccion, claves_prohibidas in CLAVES_PROHIBIDAS_EN_PR_AGENT_TOML.items():
        clave_real = claves_raiz.get(seccion)
        if clave_real is None:
            continue
        tabla = data.get(clave_real, {})
        if not isinstance(tabla, dict):
            continue
        presentes = claves_prohibidas & {k.lower() for k in tabla}
        assert not presentes, (
            f"{toml_path.name} [{clave_real}] declara claves host-only o removidas en pr-agent v0.50.0: "
            f"{sorted(presentes)}. Moverlas al host (env del workflow) si se requiere override."
        )


def test_pr_agent_toml_sin_claves_host_only_o_removidas() -> None:
    """Verifica que `.pr_agent.toml` sea TOML válido y no declare claves host-only/removidas en v0.50.0."""
    _auditar_pr_agent_toml(PR_AGENT_TOML)


def test_auditar_pr_agent_toml_rechaza_claves_host_only(tmp_path: Path) -> None:
    """Verifica que el oráculo detecte claves host-only (como github.ratelimit_retries en v0.50.0)."""
    falso_toml = tmp_path / ".pr_agent.toml"
    falso_toml.write_text("[github]\nratelimit_retries = 5\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="ratelimit_retries"):
        _auditar_pr_agent_toml(falso_toml)
