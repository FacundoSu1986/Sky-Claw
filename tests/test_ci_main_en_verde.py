"""Anclas del gate «Main en verde» (``scripts/ci_main_en_verde.py`` y ``.github/workflows/main-en-verde.yml``).

La alerta de ``main`` roto abre un issue, pero un issue no frena a nadie: el PR siguiente se mergea igual sobre un
``main`` en rojo. El gate es un check que falla mientras la última corrida TERMINADA de CI sobre ``main`` tenga en rojo
alguno de los checks obligatorios, y que se vuelve a evaluar en cada PR abierto cuando cambia el estado de ``main``: un
check que se evaluara una sola vez, al abrir el PR, quedaría en verde aunque ``main`` se rompiera una hora después.

El script habla con GitHub por un ejecutor inyectable: acá se ejerce con uno falso que responde por subcomando, así que
cada rama (verde / rojo / sin veredicto / etiqueta de salida / re-evaluación) se prueba sin red y en cualquier plataforma.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from scripts import ci_main_en_verde as gate

RAIZ = Path(__file__).resolve().parents[1]
WORKFLOW_CI = RAIZ / ".github" / "workflows" / "ci.yml"
WORKFLOW_GATE = RAIZ / ".github" / "workflows" / gate.WORKFLOW_DEL_GATE

OBLIGATORIOS = ["🔍 Lint (Ruff)", "🏷️ Type Check (Mypy)", "🧪 Tests (Pytest)", "🛡️ Security Scan"]


def _corrida(numero: int, evento: str = "push") -> dict[str, Any]:
    return {
        "databaseId": numero,
        "event": evento,
        "headSha": f"{numero:040x}",
        "url": f"https://github.com/dueño/repo/actions/runs/{numero}",
    }


def _jobs(conclusiones: dict[str, str]) -> list[dict[str, Any]]:
    """Los jobs de una corrida: los obligatorios en verde salvo lo que diga ``conclusiones``."""
    base = {nombre: "success" for nombre in OBLIGATORIOS}
    base.update(conclusiones)
    return [
        {"name": nombre, "conclusion": conclusion, "databaseId": 1000 + i}
        for i, (nombre, conclusion) in enumerate(base.items())
    ]


class GhFalso:
    """Responde ``gh`` por subcomando con datos fijos y registra cada llamada."""

    def __init__(
        self,
        corridas_de_main: list[dict[str, Any]] | None = None,
        jobs_por_corrida: dict[int, list[dict[str, Any]]] | None = None,
        etiquetas: list[str] | None = None,
        prs_abiertos: list[dict[str, Any]] | None = None,
        corridas_del_gate: dict[str, list[dict[str, Any]]] | None = None,
        rerun_falla: set[int] | None = None,
        estados_sucesivos: dict[int, list[str]] | None = None,
        borrador_falla: set[int] | None = None,
        comentario_falla: set[int] | None = None,
    ) -> None:
        self.corridas_de_main = corridas_de_main or []
        self.jobs_por_corrida = jobs_por_corrida or {}
        self.etiquetas = etiquetas or []
        self.prs_abiertos = prs_abiertos or []
        self.corridas_del_gate = corridas_del_gate or {}
        self.rerun_falla = rerun_falla or set()
        #: Lo que va devolviendo ``gh run view N --json status`` en cada consulta (una corrida que termina mientras se espera).
        self.estados_sucesivos = estados_sucesivos or {}
        self.borrador_falla = borrador_falla or set()
        self.comentario_falla = comentario_falla or set()
        self.llamadas: list[list[str]] = []

    def __call__(self, argumentos: Sequence[str]) -> str:
        args = list(argumentos)
        self.llamadas.append(args)
        if args[:2] == ["pr", "view"]:
            return json.dumps({"labels": [{"name": e} for e in self.etiquetas]})
        if args[:2] == ["pr", "list"]:
            return json.dumps(self.prs_abiertos)
        if args[:2] == ["run", "list"] and gate.WORKFLOW_DE_CI in args:
            return json.dumps(self.corridas_de_main)
        if args[:2] == ["run", "list"] and gate.WORKFLOW_DEL_GATE in args:
            return json.dumps(self.corridas_del_gate.get(args[args.index("--commit") + 1], []))
        if args[:2] == ["run", "view"] and args[-2:] == ["--json", "status"]:
            estados = self.estados_sucesivos[int(args[2])]
            return json.dumps({"status": estados.pop(0) if len(estados) > 1 else estados[0]})
        if args[:2] == ["run", "view"]:
            return json.dumps({"jobs": self.jobs_por_corrida.get(int(args[2]), [])})
        if args[:2] == ["run", "rerun"]:
            if int(args[2]) in self.rerun_falla:
                raise subprocess.CalledProcessError(1, ["gh", *args], stderr="gh run rerun falló")
            return ""
        if args[:2] == ["pr", "ready"]:
            if int(args[2]) in self.borrador_falla:
                raise subprocess.CalledProcessError(1, ["gh", *args], stderr="gh pr ready falló")
            return ""
        if args[:2] == ["pr", "comment"]:
            if int(args[2]) in self.comentario_falla:
                raise subprocess.CalledProcessError(1, ["gh", *args], stderr="gh pr comment falló")
            return ""
        raise AssertionError(f"llamada a gh no prevista: {args}")

    def reruns(self) -> list[list[str]]:
        return [llamada for llamada in self.llamadas if llamada[:2] == ["run", "rerun"]]

    def borradores(self) -> list[int]:
        """Los PRs que se pasaron a borrador (``gh pr ready N --undo``)."""
        return [int(c[2]) for c in self.llamadas if c[:2] == ["pr", "ready"] and c[3:] == ["--undo"]]

    def comentarios(self) -> dict[int, str]:
        return {int(c[2]): c[4] for c in self.llamadas if c[:2] == ["pr", "comment"]}


# ── Evaluación ────────────────────────────────────────────────────────


def test_main_en_verde_deja_pasar_el_pr() -> None:
    gh = GhFalso([_corrida(7)], {7: _jobs({})})

    veredicto = gate.evaluar(12, gh)

    assert veredicto.verde
    assert "actions/runs/7" in veredicto.mensaje


def test_un_obligatorio_en_rojo_bloquea_y_nombra_el_check_y_la_corrida() -> None:
    gh = GhFalso([_corrida(7)], {7: _jobs({"🧪 Tests (Pytest)": "failure"})})

    veredicto = gate.evaluar(12, gh)

    assert not veredicto.verde
    assert "🧪 Tests (Pytest)" in veredicto.mensaje
    assert "actions/runs/7" in veredicto.mensaje


def test_un_obligatorio_que_agoto_su_tiempo_cuenta_como_rojo() -> None:
    gh = GhFalso([_corrida(7)], {7: _jobs({"🛡️ Security Scan": "timed_out"})})

    assert not gate.evaluar(12, gh).verde


def test_un_job_que_no_es_obligatorio_en_rojo_no_bloquea() -> None:
    """El build y el POSIX informativo no son checks obligatorios: su rojo lo avisa la alerta, no frena merges."""
    jobs = [*_jobs({}), {"name": "📦 Build", "conclusion": "failure", "databaseId": 1}]
    gh = GhFalso([_corrida(7)], {7: jobs})

    assert gate.evaluar(12, gh).verde


def test_consulta_solo_corridas_terminadas_de_ci_sobre_main() -> None:
    gh = GhFalso([_corrida(7)], {7: _jobs({})})

    gate.evaluar(12, gh)

    (consulta,) = [llamada for llamada in gh.llamadas if llamada[:2] == ["run", "list"]]
    assert consulta[consulta.index("--workflow") + 1] == gate.WORKFLOW_DE_CI
    assert consulta[consulta.index("--branch") + 1] == "main"
    assert consulta[consulta.index("--status") + 1] == "completed"


@pytest.mark.parametrize("evento", ["pull_request", "pull_request_target", "workflow_run"])
def test_una_corrida_que_no_es_de_main_no_cuenta_aunque_su_rama_se_llame_main(evento: str) -> None:
    """Un PR desde un fork cuya rama se llama ``main`` aparece con ``--branch main``: su rojo no es «main roto»."""
    gh = GhFalso(
        [_corrida(9, evento), _corrida(7)],
        {9: _jobs({"🧪 Tests (Pytest)": "failure"}), 7: _jobs({})},
    )

    veredicto = gate.evaluar(12, gh)

    assert veredicto.verde
    assert "actions/runs/7" in veredicto.mensaje


@pytest.mark.parametrize("evento", sorted(gate.EVENTOS_DE_MAIN))
def test_cuentan_el_push_la_nocturna_y_la_corrida_a_pedido(evento: str) -> None:
    gh = GhFalso([_corrida(7, evento)], {7: _jobs({"🔍 Lint (Ruff)": "failure"})})

    assert not gate.evaluar(12, gh).verde


@pytest.mark.parametrize("conclusion", ["cancelled", "skipped", "neutral", "", None])
def test_una_corrida_sin_veredicto_se_saltea_y_decide_la_anterior(conclusion: str | None) -> None:
    """Una corrida cancelada no dice si ``main`` está roto: decide la anterior que sí terminó con veredicto."""
    gh = GhFalso(
        [_corrida(9), _corrida(7)],
        {9: _jobs({"🧪 Tests (Pytest)": cast(str, conclusion)}), 7: _jobs({"🧪 Tests (Pytest)": "failure"})},
    )

    veredicto = gate.evaluar(12, gh)

    assert not veredicto.verde
    assert "actions/runs/7" in veredicto.mensaje


def test_una_corrida_a_la_que_le_falta_un_obligatorio_no_tiene_veredicto() -> None:
    sin_seguridad = [j for j in _jobs({}) if j["name"] != "🛡️ Security Scan"]
    gh = GhFalso([_corrida(9), _corrida(7)], {9: sin_seguridad, 7: _jobs({"🛡️ Security Scan": "failure"})})

    assert not gate.evaluar(12, gh).verde


def test_un_rojo_gana_aunque_otro_obligatorio_de_la_misma_corrida_no_tenga_veredicto() -> None:
    gh = GhFalso([_corrida(7)], {7: _jobs({"🔍 Lint (Ruff)": "cancelled", "🧪 Tests (Pytest)": "failure"})})

    assert not gate.evaluar(12, gh).verde


def test_sin_ninguna_corrida_con_veredicto_falla_cerrado() -> None:
    """No saber el estado de ``main`` no es «está en verde»: el gate bloquea y la salida es la etiqueta."""
    gh = GhFalso([_corrida(9)], {9: _jobs({"🧪 Tests (Pytest)": "cancelled"})})

    veredicto = gate.evaluar(12, gh)

    assert not veredicto.verde
    assert gate.ETIQUETA_DE_SALIDA in veredicto.mensaje


def test_sin_corridas_de_main_falla_cerrado() -> None:
    assert not gate.evaluar(12, GhFalso()).verde


def test_la_etiqueta_de_salida_deja_pasar_el_pr_que_arregla_main() -> None:
    gh = GhFalso([_corrida(7)], {7: _jobs({"🧪 Tests (Pytest)": "failure"})}, etiquetas=[gate.ETIQUETA_DE_SALIDA])

    veredicto = gate.evaluar(12, gh)

    assert veredicto.verde
    assert gate.ETIQUETA_DE_SALIDA in veredicto.mensaje
    # Igual informa el estado real de main, para que quede en el log por qué se usó la salida.
    assert "🧪 Tests (Pytest)" in veredicto.mensaje


def test_las_etiquetas_se_leen_en_vivo_del_pr_y_no_del_evento() -> None:
    """Al re-correr el job, el payload del evento es el ORIGINAL: una etiqueta puesta después solo se ve consultándola."""
    gh = GhFalso([_corrida(7)], {7: _jobs({})})

    gate.evaluar(12, gh)

    assert ["pr", "view", "12", "--json", "labels"] in gh.llamadas


def test_una_etiqueta_parecida_no_es_la_salida() -> None:
    gh = GhFalso([_corrida(7)], {7: _jobs({"🧪 Tests (Pytest)": "failure"})}, etiquetas=["ci:repara-main-no"])

    assert not gate.evaluar(12, gh).verde


@pytest.mark.parametrize(
    "respuesta",
    ["no es json", json.dumps({"no": "es una lista"}), json.dumps([{"databaseId": "7"}])],
)
def test_una_respuesta_de_gh_que_no_se_entiende_es_un_error(respuesta: str) -> None:
    """Una forma inesperada no puede leerse como «no hay corridas en rojo»."""

    def gh(argumentos: Sequence[str]) -> str:
        if list(argumentos[:2]) == ["pr", "view"]:
            return json.dumps({"labels": []})
        return respuesta

    with pytest.raises(ValueError, match="gh"):
        gate.evaluar(12, gh)


# ── Re-evaluación ──────────────────────────────────────────────────────


def _corrida_del_gate(numero: int, estado: str = "completed", evento: str = "pull_request") -> dict[str, Any]:
    return {"databaseId": numero, "status": estado, "event": evento}


def _job_del_gate(numero: int) -> list[dict[str, Any]]:
    return [{"name": gate.NOMBRE_DEL_GATE, "conclusion": "success", "databaseId": numero}]


def test_reevaluar_vuelve_a_correr_el_gate_de_cada_pr_abierto() -> None:
    gh = GhFalso(
        prs_abiertos=[
            {"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": False},
            {"number": 2, "headRefOid": "b" * 40, "headRefName": "rama-2", "isDraft": False},
        ],
        corridas_del_gate={"a" * 40: [_corrida_del_gate(51)], "b" * 40: [_corrida_del_gate(52)]},
        jobs_por_corrida={51: _job_del_gate(501), 52: _job_del_gate(502)},
    )

    assert gate.reevaluar(gh) == 0
    assert gh.reruns() == [["run", "rerun", "51", "--job", "501"], ["run", "rerun", "52", "--job", "502"]]


def test_reevaluar_busca_la_corrida_del_gate_por_commit_y_por_la_rama_del_pr() -> None:
    """Dos PRs abiertos pueden apuntar al mismo commit desde ramas distintas: filtrar solo por commit devolvería la
    corrida de uno para los dos, y el otro conservaría su veredicto viejo."""
    gh = GhFalso(
        prs_abiertos=[
            {"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": False},
            {"number": 2, "headRefOid": "a" * 40, "headRefName": "rama-2", "isDraft": False},
        ],
    )

    gate.reevaluar(gh)

    consultas = [llamada for llamada in gh.llamadas if llamada[:2] == ["run", "list"]]
    assert [c[c.index("--branch") + 1] for c in consultas] == ["rama-1", "rama-2"]
    assert all(c[c.index("--commit") + 1] == "a" * 40 for c in consultas)


def test_reevaluar_lista_solo_los_prs_abiertos_contra_main() -> None:
    gh = GhFalso()

    gate.reevaluar(gh)

    (consulta,) = [llamada for llamada in gh.llamadas if llamada[:2] == ["pr", "list"]]
    assert consulta[consulta.index("--base") + 1] == "main"
    assert consulta[consulta.index("--state") + 1] == "open"


def test_reevaluar_usa_la_corrida_mas_nueva_del_gate_para_ese_commit() -> None:
    gh = GhFalso(
        prs_abiertos=[{"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": False}],
        corridas_del_gate={"a" * 40: [_corrida_del_gate(60), _corrida_del_gate(51)]},
        jobs_por_corrida={60: _job_del_gate(600), 51: _job_del_gate(501)},
    )

    gate.reevaluar(gh)

    assert gh.reruns() == [["run", "rerun", "60", "--job", "600"]]


class EsperaFalsa:
    """Registra cada pausa sin dormir."""

    def __init__(self) -> None:
        self.pausas: list[float] = []

    def __call__(self, segundos: float) -> None:
        self.pausas.append(segundos)


def test_reevaluar_espera_a_que_termine_un_gate_en_curso_y_despues_lo_re_corre() -> None:
    """Un gate en curso pudo haber leído las corridas de main ANTES de que terminara la que disparó esta reevaluación:
    saltearlo dejaría su veredicto viejo fijo hasta el próximo evento del PR. Se espera a que termine y se re-corre."""
    gh = GhFalso(
        prs_abiertos=[{"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": False}],
        corridas_del_gate={"a" * 40: [_corrida_del_gate(51, estado="in_progress")]},
        jobs_por_corrida={51: _job_del_gate(501)},
        estados_sucesivos={51: ["in_progress", "queued", "completed"]},
    )
    espera = EsperaFalsa()

    assert gate.reevaluar(gh, espera) == 0
    assert gh.reruns() == [["run", "rerun", "51", "--job", "501"]]
    assert len(espera.pausas) == 3


def test_un_gate_en_curso_que_no_termina_a_tiempo_pasa_el_pr_a_borrador() -> None:
    """Si nunca termina, no se puede garantizar que lea el estado nuevo: el PR pasa a borrador, que no se puede mergear."""
    gh = GhFalso(
        prs_abiertos=[{"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": False}],
        corridas_del_gate={"a" * 40: [_corrida_del_gate(51, estado="in_progress")]},
        jobs_por_corrida={51: _job_del_gate(501)},
        estados_sucesivos={51: ["in_progress"]},
    )
    espera = EsperaFalsa()

    assert gate.reevaluar(gh, espera) == 0
    assert gh.reruns() == []
    assert gh.borradores() == [1]
    assert len(espera.pausas) == gate.INTENTOS_DE_ESPERA
    # La espera total entra en el timeout del job ``reevaluar`` (10 min) con margen.
    assert gate.INTENTOS_DE_ESPERA * gate.PAUSA_DE_ESPERA <= 5 * 60


def test_la_espera_es_un_presupuesto_compartido_por_toda_la_reevaluacion() -> None:
    """Esperas por PR en serie podrían sumar más que el timeout del job: GitHub lo mataría antes de llegar a los PRs que
    faltan, que conservarían su veredicto viejo. Con un presupuesto común, el job termina y procesa todos."""
    gh = GhFalso(
        prs_abiertos=[
            {"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": False},
            {"number": 2, "headRefOid": "b" * 40, "headRefName": "rama-2", "isDraft": False},
            {"number": 3, "headRefOid": "c" * 40, "headRefName": "rama-3", "isDraft": False},
        ],
        corridas_del_gate={
            "a" * 40: [_corrida_del_gate(51, estado="in_progress")],
            "b" * 40: [_corrida_del_gate(52, estado="in_progress")],
            "c" * 40: [_corrida_del_gate(53)],
        },
        jobs_por_corrida={51: _job_del_gate(501), 52: _job_del_gate(502), 53: _job_del_gate(503)},
        estados_sucesivos={51: ["in_progress"], 52: ["in_progress"]},
    )
    espera = EsperaFalsa()

    assert gate.reevaluar(gh, espera) == 0
    assert len(espera.pausas) == gate.INTENTOS_DE_ESPERA
    assert gh.reruns() == [["run", "rerun", "53", "--job", "503"]]
    assert gh.borradores() == [1, 2]


def test_reevaluar_ignora_corridas_del_gate_que_no_son_de_un_pr() -> None:
    gh = GhFalso(
        prs_abiertos=[{"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": False}],
        corridas_del_gate={"a" * 40: [_corrida_del_gate(70, evento="workflow_dispatch"), _corrida_del_gate(51)]},
        jobs_por_corrida={51: _job_del_gate(501)},
    )

    gate.reevaluar(gh)

    assert gh.reruns() == [["run", "rerun", "51", "--job", "501"]]


def test_reevaluar_sin_corrida_del_gate_no_falla() -> None:
    """Un PR abierto antes de que existiera el gate no tiene corrida: su check falta y eso ya bloquea a la vista."""
    gh = GhFalso(prs_abiertos=[{"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": False}])

    assert gate.reevaluar(gh) == 0
    assert gh.reruns() == []


def test_un_rerun_rechazado_pasa_el_pr_a_borrador_y_sigue_con_los_demas() -> None:
    """GitHub rechaza el rerun a los 30 días de la corrida inicial o tras 50 reruns: el check quedaría fijo en su último
    veredicto, quizá verde con main roto. Un borrador no se puede mergear; marcarlo listo corre el gate de cero."""
    gh = GhFalso(
        prs_abiertos=[
            {"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": False},
            {"number": 2, "headRefOid": "b" * 40, "headRefName": "rama-2", "isDraft": False},
        ],
        corridas_del_gate={"a" * 40: [_corrida_del_gate(51)], "b" * 40: [_corrida_del_gate(52)]},
        jobs_por_corrida={51: _job_del_gate(501), 52: _job_del_gate(502)},
        rerun_falla={51},
    )

    assert gate.reevaluar(gh) == 0
    assert ["run", "rerun", "52", "--job", "502"] in gh.reruns()
    assert gh.borradores() == [1]
    assert "Ready for review" in gh.comentarios()[1]
    # El motivo es el mensaje de GitHub (el stderr de gh), no el texto genérico de la excepción.
    assert "gh run rerun falló" in gh.comentarios()[1]


def test_una_corrida_sin_el_job_del_gate_pasa_el_pr_a_borrador() -> None:
    gh = GhFalso(
        prs_abiertos=[{"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": False}],
        corridas_del_gate={"a" * 40: [_corrida_del_gate(51)]},
        jobs_por_corrida={51: []},
    )

    assert gate.reevaluar(gh) == 0
    assert gh.borradores() == [1]


def test_una_corrida_sin_ningun_job_no_tapa_a_la_que_publico_el_check() -> None:
    """Varias etiquetas puestas a la vez (Dependabot al abrir el PR) crean corridas en el mismo segundo, y la concurrencia
    cancela algunas antes de que arranque un job. GitHub puede listarlas primero, pero no publicaron ningún check: el
    veredicto a refrescar es el de la corrida siguiente (PRs #1000, #1116 y #1323)."""
    gh = GhFalso(
        prs_abiertos=[{"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": False}],
        corridas_del_gate={"a" * 40: [_corrida_del_gate(n) for n in (63, 62, 61, 51)]},
        jobs_por_corrida={63: [], 62: [], 61: _job_del_gate(601), 51: _job_del_gate(501)},
    )

    assert gate.reevaluar(gh) == 0
    assert gh.reruns() == [["run", "rerun", "61", "--job", "601"]]
    assert gh.borradores() == []


def test_un_gate_en_curso_que_termina_cancelado_sin_jobs_no_tapa_al_anterior() -> None:
    gh = GhFalso(
        prs_abiertos=[{"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": False}],
        corridas_del_gate={"a" * 40: [_corrida_del_gate(61, estado="queued"), _corrida_del_gate(51)]},
        jobs_por_corrida={61: [], 51: _job_del_gate(501)},
        estados_sucesivos={61: ["completed"]},
    )

    assert gate.reevaluar(gh, EsperaFalsa()) == 0
    assert gh.reruns() == [["run", "rerun", "51", "--job", "501"]]


@pytest.mark.parametrize(
    "jobs",
    [
        pytest.param({61: [], 51: []}, id="ninguna-tiene-jobs"),
        pytest.param({61: [{"name": "otro", "databaseId": 1}], 51: _job_del_gate(501)}, id="con-jobs-pero-sin-el-gate"),
        pytest.param({61: _job_del_gate(601) * 2, 51: _job_del_gate(501)}, id="el-gate-repetido"),
    ],
)
def test_solo_se_saltea_la_corrida_vacia_lo_demas_falla_cerrado(jobs: dict[int, list[dict[str, Any]]]) -> None:
    """Saltear una corrida CON jobs pero sin el gate escondería un cambio en el workflow; y si ninguna tiene jobs, no hay
    veredicto que refrescar (PR #1109). En los dos casos el PR se bloquea, como antes."""
    gh = GhFalso(
        prs_abiertos=[{"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": False}],
        corridas_del_gate={"a" * 40: [_corrida_del_gate(61), _corrida_del_gate(51)]},
        jobs_por_corrida=jobs,
        borrador_falla={1},
    )

    assert gate.reevaluar(gh) == 1
    assert gh.reruns() == []


def test_si_no_puede_pasarlo_a_borrador_el_job_queda_en_rojo() -> None:
    """El único caso en que un PR queda SIN protección: el job tiene que quedar rojo, a la vista."""
    gh = GhFalso(
        prs_abiertos=[{"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": False}],
        corridas_del_gate={"a" * 40: [_corrida_del_gate(51)]},
        jobs_por_corrida={51: _job_del_gate(501)},
        rerun_falla={51},
        borrador_falla={1},
    )

    assert gate.reevaluar(gh) == 1


def test_si_falla_solo_el_comentario_el_pr_igual_queda_protegido() -> None:
    gh = GhFalso(
        prs_abiertos=[{"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": False}],
        corridas_del_gate={"a" * 40: [_corrida_del_gate(51)]},
        jobs_por_corrida={51: _job_del_gate(501)},
        rerun_falla={51},
        comentario_falla={1},
    )

    assert gate.reevaluar(gh) == 0
    assert gh.borradores() == [1]


def test_un_borrador_no_se_reevalua() -> None:
    """Un borrador no se puede mergear; al marcarlo listo (``ready_for_review``) el gate corre de cero. Saltearlo
    además no gasta reruns de su corrida."""
    gh = GhFalso(
        prs_abiertos=[
            {"number": 1, "headRefOid": "a" * 40, "headRefName": "rama-1", "isDraft": True},
            {"number": 2, "headRefOid": "b" * 40, "headRefName": "rama-2", "isDraft": False},
        ],
        corridas_del_gate={"a" * 40: [_corrida_del_gate(51)], "b" * 40: [_corrida_del_gate(52)]},
        jobs_por_corrida={51: _job_del_gate(501), 52: _job_del_gate(502)},
    )

    assert gate.reevaluar(gh) == 0
    assert gh.reruns() == [["run", "rerun", "52", "--job", "502"]]
    assert not [c for c in gh.llamadas if c[:2] == ["run", "list"] and "a" * 40 in c]


# ── Punto de entrada ───────────────────────────────────────────────────


def test_evaluar_sin_el_numero_de_pr_sale_con_error_de_uso() -> None:
    assert gate.main(["evaluar"], {}, GhFalso()) == 2


def test_evaluar_devuelve_1_con_main_en_rojo_y_0_en_verde() -> None:
    rojo = GhFalso([_corrida(7)], {7: _jobs({"🧪 Tests (Pytest)": "failure"})})
    verde = GhFalso([_corrida(7)], {7: _jobs({})})

    assert gate.main(["evaluar"], {"PR": "12"}, rojo) == 1
    assert gate.main(["evaluar"], {"PR": "12"}, verde) == 0


def test_un_subcomando_desconocido_sale_con_error_de_uso() -> None:
    assert gate.main(["otro"], {}, GhFalso()) == 2


# ── Anclas contra el YAML real ─────────────────────────────────────────


def _cargar(ruta: Path) -> dict[str, Any]:
    return cast(dict[str, Any], yaml.safe_load(ruta.read_text(encoding="utf-8")))


def _disparadores(workflow: dict[str, Any]) -> dict[str, Any]:
    """PyYAML lee la clave ``on`` como el booleano ``True`` (YAML 1.1)."""
    return cast(dict[str, Any], workflow.get("on", workflow.get(True)))


def test_los_obligatorios_del_gate_son_los_nombres_de_los_jobs_que_publica_ci() -> None:
    """Igualdad literal con los cuatro checks que exige la protección de ``main``, y cada uno existe en ``ci.yml``: si
    un job cambia de nombre, el gate no puede quedar mirando un check que ya no existe (eso sería «sin veredicto»)."""
    nombres_en_ci = [job["name"] for job in _cargar(WORKFLOW_CI)["jobs"].values()]

    assert list(gate.CHECKS_OBLIGATORIOS) == OBLIGATORIOS
    assert all(nombres_en_ci.count(nombre) == 1 for nombre in gate.CHECKS_OBLIGATORIOS)


def test_los_eventos_de_main_son_todos_los_disparadores_de_ci_salvo_el_pr() -> None:
    """Si ``ci.yml`` gana un disparador nuevo, el gate tiene que decidir si cuenta: esto lo obliga."""
    disparadores_de_main = frozenset(_disparadores(_cargar(WORKFLOW_CI))) - {"pull_request"}

    assert disparadores_de_main == gate.EVENTOS_DE_MAIN


def test_el_workflow_de_ci_del_gate_es_el_archivo_real() -> None:
    assert (WORKFLOW_CI.parent / gate.WORKFLOW_DE_CI).resolve() == WORKFLOW_CI.resolve()


def test_el_gate_corre_en_cada_cambio_del_pr_y_al_terminar_ci_sobre_main() -> None:
    """``labeled``/``unlabeled``: poner o sacar la etiqueta de salida re-evalúa en el acto. ``workflow_run``: cada vez
    que termina una corrida de CI sobre main se re-evalúan los PRs abiertos. Ningún otro disparador."""
    workflow = _cargar(WORKFLOW_GATE)
    nombre_de_ci = _cargar(WORKFLOW_CI)["name"]

    assert _disparadores(workflow) == {
        "pull_request": {
            "branches": ["main"],
            "types": ["opened", "synchronize", "reopened", "ready_for_review", "labeled", "unlabeled"],
        },
        "workflow_run": {"workflows": [nombre_de_ci], "types": ["completed"], "branches": ["main"]},
        "workflow_dispatch": None,
    }


def test_el_check_se_llama_como_el_que_exigira_la_proteccion_y_solo_corre_en_prs() -> None:
    jobs = _cargar(WORKFLOW_GATE)["jobs"]

    assert set(jobs) == {"gate", "reevaluar"}
    assert jobs["gate"]["name"] == gate.NOMBRE_DEL_GATE == "🚦 Main en verde"
    assert jobs["gate"]["if"] == "${{ github.event_name == 'pull_request' }}"
    assert jobs["reevaluar"]["if"] == (
        "${{ github.event_name == 'workflow_dispatch' || "
        "(github.event_name == 'workflow_run' && github.event.workflow_run.event != 'pull_request') }}"
    )
    # Aislado: sin needs y sin dependientes, re-correrlo no arrastra a ningún otro job.
    assert all("needs" not in job for job in jobs.values())


def test_permisos_minimos_enumerados_por_job() -> None:
    workflow = _cargar(WORKFLOW_GATE)

    assert workflow["permissions"] == {"contents": "read"}
    assert {nombre: job.get("permissions") for nombre, job in workflow["jobs"].items()} == {
        "gate": {"contents": "read", "actions": "read", "pull-requests": "read"},
        # ``pull-requests: write``: pasar a borrador el PR cuyo gate no se pudo re-evaluar (y comentarle por qué).
        "reevaluar": {"contents": "read", "actions": "write", "pull-requests": "write"},
    }


def test_la_concurrencia_agrupa_por_pr_y_deja_una_sola_reevaluacion() -> None:
    """Por PR y COMMIT: un evento nuevo sobre el mismo commit (una etiqueta) cancela la evaluación vieja, pero re-correr
    el gate de un commit viejo (la reevaluación encontró el head anterior justo antes de un push) no cancela el gate del
    commit nuevo, que quedaría «cancelado» y bloquearía el PR sin motivo. Reevaluación: la más nueva cancela a la
    anterior (re-corre TODOS los PRs con el estado más reciente). Un ``workflow_run`` de un PR desde un fork cuya rama
    se llama ``main`` no hace nada y va a su propio grupo: en el de ``reevaluar`` cancelaría una reevaluación real."""
    assert _cargar(WORKFLOW_GATE)["concurrency"] == {
        "group": (
            "${{ github.workflow }}-${{ github.event.pull_request && format('{0}-{1}', "
            "github.event.pull_request.number, github.event.pull_request.head.sha) || "
            "(github.event.workflow_run.event == 'pull_request' && github.run_id) || 'reevaluar' }}"
        ),
        "cancel-in-progress": True,
    }


def test_toda_accion_del_gate_esta_fijada_por_sha_y_sin_credenciales_persistidas() -> None:
    fijada = re.compile(r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$")
    pasos = [paso for job in _cargar(WORKFLOW_GATE)["jobs"].values() for paso in job["steps"]]
    acciones = [paso for paso in pasos if "uses" in paso]

    assert acciones and all(fijada.match(str(paso["uses"])) for paso in acciones)
    assert all(paso["with"] == {"persist-credentials": False} for paso in acciones)


def test_el_gate_no_interpola_expresiones_en_run_y_le_pasa_lo_que_el_script_lee() -> None:
    """Los datos entran por ``env`` (nunca ``${{ }}`` dentro de ``run``) y son exactamente los que el script lee."""
    jobs = _cargar(WORKFLOW_GATE)["jobs"]
    pasos_con_run = {nombre: [p for p in job["steps"] if "run" in p] for nombre, job in jobs.items()}

    assert all("${{" not in str(p["run"]) for pasos in pasos_con_run.values() for p in pasos)
    ((paso_gate,), (paso_reevaluar,)) = pasos_con_run["gate"], pasos_con_run["reevaluar"]
    assert paso_gate["run"] == "python3 scripts/ci_main_en_verde.py evaluar"
    assert paso_reevaluar["run"] == "python3 scripts/ci_main_en_verde.py reevaluar"
    assert paso_gate["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "GH_REPO": "${{ github.repository }}",
        "PR": "${{ github.event.pull_request.number }}",
    }
    assert paso_reevaluar["env"] == {"GH_TOKEN": "${{ github.token }}", "GH_REPO": "${{ github.repository }}"}


# --- Fallas de ``gh`` (episodio del 2026-12-04: ``gh run view --json jobs`` salió con 1 durante ~1 h y el log solo
# mostró un traceback, sin el mensaje de GitHub). La propiedad: *una falla de gh se reintenta y, si persiste, el gate
# falla cerrado DICIENDO qué contestó GitHub* — nunca traceback mudo, nunca «verde» por no saber.


class _ProcesoFalso:
    """Reemplazo de ``subprocess.run`` que falla las primeras ``fallas`` veces con un stderr de GitHub."""

    def __init__(self, fallas: int, stderr: str = "HTTP 502: Bad Gateway") -> None:
        self.fallas = fallas
        self.stderr = stderr
        self.llamadas = 0

    def __call__(self, argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        self.llamadas += 1
        if self.llamadas <= self.fallas:
            raise subprocess.CalledProcessError(1, list(argv), output="", stderr=self.stderr)
        return subprocess.CompletedProcess(list(argv), 0, stdout='{"ok": true}', stderr="")


def test_una_falla_transitoria_de_gh_se_reintenta(monkeypatch: pytest.MonkeyPatch) -> None:
    proceso = _ProcesoFalso(fallas=gate.INTENTOS_DE_GH - 1)
    pausas: list[float] = []
    monkeypatch.setattr(gate.subprocess, "run", proceso)
    monkeypatch.setattr(gate.time, "sleep", pausas.append)

    assert gate._gh(["run", "view", "1", "--json", "jobs"]) == '{"ok": true}'
    assert proceso.llamadas == gate.INTENTOS_DE_GH
    assert len(pausas) == gate.INTENTOS_DE_GH - 1


def test_una_falla_persistente_de_gh_lleva_el_mensaje_de_github(monkeypatch: pytest.MonkeyPatch) -> None:
    proceso = _ProcesoFalso(fallas=99, stderr="HTTP 502: Bad Gateway")
    monkeypatch.setattr(gate.subprocess, "run", proceso)
    monkeypatch.setattr(gate.time, "sleep", lambda _s: None)

    with pytest.raises(subprocess.CalledProcessError) as exc:
        gate._gh(["run", "view", "1", "--json", "jobs"])

    assert proceso.llamadas == gate.INTENTOS_DE_GH
    assert "HTTP 502: Bad Gateway" in str(exc.value)


def test_evaluar_con_gh_caido_falla_cerrado_y_nombra_el_error_sin_traceback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def gh(argumentos: Sequence[str]) -> str:
        raise subprocess.CalledProcessError(1, ["gh", *argumentos], stderr="HTTP 502: Bad Gateway")

    assert gate.main(["evaluar"], {"PR": "7"}, gh) == 1
    err = capsys.readouterr().err
    assert "HTTP 502: Bad Gateway" in err
    assert "Traceback" not in err


def test_un_timeout_transitorio_de_gh_tambien_se_reintenta(monkeypatch: pytest.MonkeyPatch) -> None:
    """PR-Agent #1078: un ``TimeoutExpired`` es tan transitorio como un 5xx y debe entrar a la misma política."""
    llamadas = 0

    def run(argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        nonlocal llamadas
        llamadas += 1
        if llamadas < gate.INTENTOS_DE_GH:
            raise subprocess.TimeoutExpired(list(argv), 60)
        return subprocess.CompletedProcess(list(argv), 0, stdout="ok", stderr="")

    monkeypatch.setattr(gate.subprocess, "run", run)
    monkeypatch.setattr(gate.time, "sleep", lambda _s: None)

    assert gate._gh(["run", "view", "1"]) == "ok"
    assert llamadas == gate.INTENTOS_DE_GH


def test_un_timeout_persistente_de_gh_se_propaga(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(list(argv), 60)

    monkeypatch.setattr(gate.subprocess, "run", run)
    monkeypatch.setattr(gate.time, "sleep", lambda _s: None)

    with pytest.raises(subprocess.TimeoutExpired):
        gate._gh(["run", "view", "1"])


@pytest.mark.parametrize("subcomando,entorno", [("evaluar", {"PR": "7"}), ("reevaluar", {})])
def test_los_dos_subcomandos_con_gh_caido_fallan_cerrado_nombrando_el_error(
    subcomando: str, entorno: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    """``_gh`` es un recurso de dos superficies: ninguna puede caer con traceback mudo (PR-Agent #1078)."""

    def gh(argumentos: Sequence[str]) -> str:
        raise gate.ErrorDeGh(1, ["gh", *argumentos], "", "HTTP 502: Bad Gateway")

    assert gate.main([subcomando], entorno, gh) == 1
    err = capsys.readouterr().err
    assert "HTTP 502: Bad Gateway" in err
    assert "Traceback" not in err


@pytest.fixture(autouse=True)
def _presupuesto_de_reintentos_limpio(monkeypatch: pytest.MonkeyPatch) -> None:
    """El tope de reintentos es estado del proceso: cada test arranca con el presupuesto entero."""
    monkeypatch.setattr(gate, "_limite_de_reintentos", None)


@pytest.mark.parametrize("mutacion", sorted(gate.MUTACIONES_DE_GH))
def test_una_mutacion_de_gh_no_se_reintenta(mutacion: tuple[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """CodeRabbit #1078: un timeout no dice si GitHub aplicó el cambio; repetir ``pr comment`` duplica el aviso."""
    proceso = _ProcesoFalso(fallas=1)
    monkeypatch.setattr(gate.subprocess, "run", proceso)
    monkeypatch.setattr(gate.time, "sleep", lambda _s: None)

    with pytest.raises(subprocess.CalledProcessError):
        gate._gh([*mutacion, "7"])

    assert proceso.llamadas == 1


def test_las_mutaciones_congeladas_son_todas_las_que_el_script_ejecuta() -> None:
    """Censo por AST: todo ``ejecutar([...])`` con verbo que no sea de lectura está en ``MUTACIONES_DE_GH``."""
    import ast

    arbol = ast.parse(Path(gate.__file__).read_text(encoding="utf-8"))
    pares: set[tuple[str, str]] = set()
    for nodo in ast.walk(arbol):
        if (
            isinstance(nodo, ast.Call)
            and isinstance(nodo.func, ast.Name)
            and nodo.func.id == "ejecutar"
            and nodo.args
            and isinstance(nodo.args[0], ast.List)
        ):
            verbo, accion = (cast(ast.Constant, e).value for e in nodo.args[0].elts[:2])
            pares.add((str(verbo), str(accion)))
    lecturas = {par for par in pares if par[1] in {"view", "list"}}
    assert pares - lecturas == gate.MUTACIONES_DE_GH


def test_los_reintentos_se_cortan_al_agotar_el_presupuesto_del_proceso(monkeypatch: pytest.MonkeyPatch) -> None:
    """CodeRabbit #1078: los reintentos no salen del ``Presupuesto`` de esperas; sin tope, un GitHub caído consume el
    timeout del job antes de llegar al resto de los PRs."""
    reloj = [0.0]
    proceso = _ProcesoFalso(fallas=99)
    monkeypatch.setattr(gate.subprocess, "run", proceso)
    monkeypatch.setattr(gate.time, "monotonic", lambda: reloj[0])
    monkeypatch.setattr(gate.time, "sleep", lambda s: reloj.__setitem__(0, reloj[0] + s))

    with pytest.raises(subprocess.CalledProcessError):
        gate._gh(["run", "view", "1"])
    assert proceso.llamadas == gate.INTENTOS_DE_GH

    reloj[0] = gate.PRESUPUESTO_DE_REINTENTOS_DE_GH  # el proceso ya gastó su presupuesto
    proceso.llamadas = 0
    with pytest.raises(subprocess.CalledProcessError):
        gate._gh(["run", "view", "2"])
    assert proceso.llamadas == 1


def test_un_reintento_no_dura_mas_que_lo_que_queda_del_presupuesto(monkeypatch: pytest.MonkeyPatch) -> None:
    """CodeRabbit #1078: el tope acota el tiempo total de los reintentos, no sólo cuándo arrancan."""
    reloj = [0.0]
    timeouts: list[float] = []

    def run(argv: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        timeouts.append(kwargs["timeout"])
        reloj[0] += kwargs["timeout"]
        raise subprocess.TimeoutExpired(list(argv), kwargs["timeout"])

    monkeypatch.setattr(gate.subprocess, "run", run)
    monkeypatch.setattr(gate.time, "monotonic", lambda: reloj[0])
    monkeypatch.setattr(gate.time, "sleep", lambda s: reloj.__setitem__(0, reloj[0] + s))

    with pytest.raises(subprocess.TimeoutExpired):
        gate._gh(["run", "view", "1"])

    assert timeouts[0] == 60.0
    assert reloj[0] - timeouts[0] <= gate.PRESUPUESTO_DE_REINTENTOS_DE_GH


# ── Plazo total de la reevaluación ─────────────────────────────────────


@pytest.fixture(autouse=True)
def _sin_plazo_vigente(monkeypatch: pytest.MonkeyPatch) -> None:
    """El plazo de la reevaluación es estado del proceso: ningún test hereda el de otro."""
    monkeypatch.setattr(gate, "_fin_del_plazo", None)


class GhLento(GhFalso):
    """``GhFalso`` donde cada llamada consume ``demora`` segundos de un reloj falso (GitHub lento)."""

    def __init__(self, reloj: list[float], demora: float, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.reloj = reloj
        self.demora = demora

    def __call__(self, argumentos: Sequence[str]) -> str:
        self.reloj[0] += self.demora
        return super().__call__(argumentos)


def _prs(cantidad: int) -> dict[str, Any]:
    commits = [f"{i:040d}" for i in range(1, cantidad + 1)]
    return {
        "prs_abiertos": [
            {"number": i, "headRefOid": c, "headRefName": f"rama-{i}", "isDraft": False}
            for i, c in enumerate(commits, start=1)
        ],
        "corridas_del_gate": {c: [_corrida_del_gate(50 + i)] for i, c in enumerate(commits, start=1)},
        "jobs_por_corrida": {50 + i: _job_del_gate(500 + i) for i in range(1, cantidad + 1)},
    }


def test_con_github_lento_los_prs_que_no_entran_en_el_plazo_dejan_el_job_en_rojo_nombrados(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CodeRabbit #1078: sin plazo total la corrida pasa el timeout del job y los PRs restantes conservan su veredicto
    viejo sin que nadie los retome. Con plazo, los que no entran se nombran y el job sale en rojo (falla cerrado)."""
    reloj = [1000.0]
    monkeypatch.setattr(gate.time, "monotonic", lambda: reloj[0])
    espera = EsperaFalsa()
    # Cada PR hace 3 llamadas (run list, run view, run rerun): 3 × 50 s = 150 s por PR.
    gh = GhLento(reloj, demora=50.0, **_prs(6))

    assert gate.reevaluar(gh, espera) == 1

    re_evaluados = [int(r[2]) - 50 for r in gh.reruns()]
    pendientes = [n for n in range(1, 7) if n not in re_evaluados]
    assert re_evaluados and pendientes  # el plazo cortó a mitad de la lista
    assert re_evaluados == list(range(1, len(re_evaluados) + 1))
    err = capsys.readouterr().err
    for numero in pendientes:
        assert f"#{numero}" in err
    # Los pendientes no se tocan (ni rerun ni borrador): seguir hablando con un GitHub lento es lo que agotó el plazo.
    assert gh.borradores() == []
    # La corrida termina dentro del plazo más, a lo sumo, una llamada en vuelo.
    assert reloj[0] - 1000.0 <= gate.PLAZO_DE_REEVALUACION + gh.demora


def test_sin_demoras_el_plazo_no_cambia_el_resultado(monkeypatch: pytest.MonkeyPatch) -> None:
    reloj = [0.0]
    monkeypatch.setattr(gate.time, "monotonic", lambda: reloj[0])
    gh = GhLento(reloj, demora=0.0, **_prs(6))

    assert gate.reevaluar(gh, EsperaFalsa()) == 0
    assert len(gh.reruns()) == 6


def test_una_espera_por_un_gate_en_curso_no_pasa_el_plazo(monkeypatch: pytest.MonkeyPatch) -> None:
    """El ``Presupuesto`` de pausas no sabe cuánto tardó ``gh``: la pausa también respeta el plazo total."""
    reloj = [0.0]
    monkeypatch.setattr(gate.time, "monotonic", lambda: reloj[0])

    def espera(segundos: float) -> None:
        reloj[0] += segundos

    datos = _prs(1)
    datos["corridas_del_gate"] = {k: [_corrida_del_gate(51, estado="in_progress")] for k in datos["corridas_del_gate"]}
    gh = GhLento(reloj, demora=gate.PLAZO_DE_REEVALUACION - 25, estados_sucesivos={51: ["in_progress"]}, **datos)

    gate.reevaluar(gh, espera)

    assert gh.reruns() == []
    assert reloj[0] <= gate.PLAZO_DE_REEVALUACION + gh.demora


def test_el_primer_intento_de_gh_no_dura_mas_que_lo_que_queda_del_plazo(monkeypatch: pytest.MonkeyPatch) -> None:
    """El primer intento tenía ``timeout=60`` fijo: con el plazo vigente, se acota a lo que queda (mínimo 1 s)."""
    reloj = [100.0]
    timeouts: list[float] = []

    def run(argv: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        timeouts.append(kwargs["timeout"])
        return subprocess.CompletedProcess(list(argv), 0, stdout="ok", stderr="")

    monkeypatch.setattr(gate.subprocess, "run", run)
    monkeypatch.setattr(gate.time, "monotonic", lambda: reloj[0])
    monkeypatch.setattr(gate, "_fin_del_plazo", 112.0)

    gate._gh(["run", "view", "1"])
    reloj[0] = 200.0
    gate._gh(["run", "view", "2"])

    assert timeouts == [12.0, 1.0]


def test_un_reintento_de_gh_no_arranca_si_su_pausa_pasa_el_plazo(monkeypatch: pytest.MonkeyPatch) -> None:
    reloj = [0.0]
    proceso = _ProcesoFalso(fallas=99)
    monkeypatch.setattr(gate.subprocess, "run", proceso)
    monkeypatch.setattr(gate.time, "monotonic", lambda: reloj[0])
    monkeypatch.setattr(gate.time, "sleep", lambda s: reloj.__setitem__(0, reloj[0] + s))
    monkeypatch.setattr(gate, "_fin_del_plazo", 2.0)

    with pytest.raises(subprocess.CalledProcessError):
        gate._gh(["run", "view", "1"])
    assert proceso.llamadas == 1


def test_el_plazo_de_reevaluar_deja_margen_dentro_del_timeout_del_job() -> None:
    """Plazo + una llamada en vuelo (60 s) + pasar a borrador (2 × 60 s) + checkout (~60 s) < timeout del job."""
    minutos = _cargar(WORKFLOW_GATE)["jobs"]["reevaluar"]["timeout-minutes"]
    assert minutos * 60 >= gate.PLAZO_DE_REEVALUACION + 60 + 2 * 60 + 60


class GhQueVenceElPlazoAlPasarABorrador(GhFalso):
    """``GhFalso`` donde ``gh pr ready --undo`` termina justo cuando vence el plazo (GitHub lento en el respaldo)."""

    def __init__(self, reloj: list[float], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.reloj = reloj

    def __call__(self, argumentos: Sequence[str]) -> str:
        salida = super().__call__(argumentos)
        if list(argumentos[:2]) == ["pr", "ready"]:
            self.reloj[0] = gate.PLAZO_DE_REEVALUACION
        return salida


def test_si_el_plazo_vence_durante_el_respaldo_a_borrador_igual_se_nombran_los_prs_restantes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Codex #1083: el plazo vence mientras ``pr ready --undo`` está en vuelo. El ``pr comment`` siguiente ya no arranca
    (``PlazoVencidoError``), pero eso no puede escapar del bucle: el PR queda en borrador (protegido) y los restantes se
    nombran como sin evaluar, en vez de reportar que falló el listado de PRs."""
    reloj = [0.0]
    monkeypatch.setattr(gate.time, "monotonic", lambda: reloj[0])
    gh = GhQueVenceElPlazoAlPasarABorrador(reloj, rerun_falla={51}, **_prs(3))

    assert gate.main(["reevaluar"], {}, gh) == 1

    err = capsys.readouterr().err
    assert gh.borradores() == [1]
    assert "no se pudo listar" not in err
    assert "#2" in err and "#3" in err
