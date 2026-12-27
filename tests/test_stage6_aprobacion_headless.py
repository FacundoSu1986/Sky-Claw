"""El build headless de la etapa 6 muta: ninguna superficie lo lanza sin que el operador lo apruebe.

La vía asistida no pregunta (la construcción la hace el operador), así que el pedido no puede vivir en el gate de
tools destructivas: abriría un modal por nada. Lo exige el punto único de enrutado y falla cerrado, de modo que una
superficie nueva que se olvide de pasar su canal no construye.

Segunda propiedad del mismo punto: todo resultado deja UN registro. Los rechazos y el resultado headless salían
antes de la línea que registra, y una corrida real por la GUI no dejaba evidencia.
"""

from __future__ import annotations

import ast
import json
import logging
import pathlib
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.orchestrator.dispatcher_dependencies import build_wrye_bash_pipeline
from sky_claw.app.orchestrator.supervisor import SupervisorAgent
from sky_claw.app.security.hitl import Decision
from sky_claw.local.tools import wrye_bash_service
from sky_claw.local.tools.wrye_bash_service import WryeBashPipelineService

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
_HEADLESS = {"mode": "headless_experimental", "operator_opt_in": True, "agent_opt_in": True, "profile": "LAB"}
_CONSTRUIDO = {
    "success": True,
    "message": "verificado e inactivo",
    "confirmed_terminal": True,
    "terminality_unknown": False,
    "terminal_state": "confirmed",
    "rollback_forbidden": False,
    "artifact_verified": True,
    "patch_inactive": True,
}


class _Guard:
    def __init__(self, decision: Decision | None = None, error: Exception | None = None) -> None:
        self.decision, self.error = decision, error
        self.pedidos: list[dict[str, Any]] = []

    async def request_approval(self, **pedido: Any) -> Decision:
        self.pedidos.append(pedido)
        if self.error is not None:
            raise self.error
        assert self.decision is not None
        return self.decision


@pytest.fixture(autouse=True)
def _loot_ya_corrio(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(WryeBashPipelineService, "_stage_guard", AsyncMock(return_value=None))


def _servicio(opciones: dict[str, Any] | None = None, *, respuesta: Any = None) -> tuple[Any, AsyncMock]:
    backend = AsyncMock(return_value=dict(_CONSTRUIDO)) if respuesta is None else AsyncMock(**respuesta)
    servicio = WryeBashPipelineService(
        stage6_options=_HEADLESS if opciones is None else opciones, headless_backend=backend
    )
    return servicio, backend


async def _por_dispatcher(servicio: Any, guard: Any, fase: str) -> dict[str, Any]:
    from sky_claw.app.comandos.construir_bashed_patch import aprobador_de_la_gui

    canal = aprobador_de_la_gui(guard)
    return await build_wrye_bash_pipeline(service=servicio, default_profile="LAB", aprobar_construccion=canal)(
        fase=fase
    )


async def _por_supervisor(servicio: Any, guard: Any, fase: str) -> dict[str, Any]:
    supervisor = SupervisorAgent.__new__(SupervisorAgent)
    supervisor._wrye_bash_service = servicio
    supervisor.profile_name = "LAB"
    supervisor._hitl_guard = guard
    return await supervisor.execute_wrye_bash_pipeline(fase=fase)


async def _por_agente(servicio: Any, guard: Any, fase: str) -> dict[str, Any]:
    registro = AsyncToolRegistry(
        registry=MagicMock(),
        mo2=MagicMock(),
        sync_engine=MagicMock(),
        mo2_profile="LAB",
        wrye_bash_service=servicio,
        hitl=guard,
    )
    resultado: dict[str, Any] = json.loads(await registro.execute("generate_bashed_patch", {"fase": fase}))
    return resultado


#: Una receta por superficie que llama al enrutado; ``test_el_enrutado_asistido_tiene_exactamente_tres_superficies``
#: congela que son estas tres.
SUPERFICIES: dict[str, Callable[..., Awaitable[dict[str, Any]]]] = {
    "dispatcher": _por_dispatcher,
    "supervisor": _por_supervisor,
    "agente": _por_agente,
}


@pytest.mark.parametrize(
    "guard",
    [None, _Guard(Decision.DENIED), _Guard(Decision.TIMEOUT), _Guard(error=RuntimeError("canal caído"))],
    ids=["sin_canal", "rechazado", "vencido", "canal_caido"],
)
@pytest.mark.parametrize("superficie", SUPERFICIES)
async def test_sin_aprobacion_no_construye(superficie: str, guard: _Guard | None) -> None:
    servicio, backend = _servicio()

    resultado = await SUPERFICIES[superficie](servicio, guard, "preparar")

    backend.assert_not_awaited()
    assert resultado["success"] is False
    assert resultado["reason"] == "HITLApprovalDenied"
    assert resultado["message"].startswith("No se construyó el Bashed Patch: ")
    assert not resultado.get("pendiente") and not resultado.get("build_success")


@pytest.mark.parametrize("superficie", SUPERFICIES)
async def test_con_aprobacion_construye_y_todas_muestran_el_mismo_texto(superficie: str) -> None:
    from sky_claw.app.comandos.construir_bashed_patch import texto_de_aprobacion

    servicio, backend = _servicio()
    guard = _Guard(Decision.APPROVED)

    resultado = await SUPERFICIES[superficie](servicio, guard, "preparar")

    assert resultado["build_success"] is True
    backend.assert_awaited_once_with(profile="LAB", fase="preparar")
    [pedido] = guard.pedidos
    texto = texto_de_aprobacion("LAB")
    assert (pedido["reason"], pedido["detail"]) == (texto.motivo, texto.detalle)
    assert pedido["category"] == "tool_execution"


@pytest.mark.parametrize("superficie", SUPERFICIES)
@pytest.mark.parametrize(
    ("opciones", "fase"),
    [(_HEADLESS, "verificar"), ({"mode": "assisted"}, "preparar"), ({"mode": "assisted"}, "verificar")],
)
async def test_lo_que_no_muta_no_pregunta(superficie: str, opciones: dict[str, Any], fase: str) -> None:
    servicio, _backend = _servicio(opciones)
    servicio.preparar_etapa_asistida = AsyncMock(return_value={"success": False, "message": "asistida"})
    servicio.verificar_etapa_asistida = AsyncMock(return_value={"success": True, "message": ""})
    guard = _Guard(Decision.DENIED)

    resultado = await SUPERFICIES[superficie](servicio, guard, fase)

    assert guard.pedidos == []
    assert resultado.get("reason") != "HITLApprovalDenied"


async def test_no_se_pide_aprobar_lo_que_se_va_a_rechazar() -> None:
    guard = _Guard(Decision.APPROVED)
    for opciones in ({**_HEADLESS, "profile": "OTRO"}, {**_HEADLESS, "agent_opt_in": False}):
        servicio, backend = _servicio(opciones)
        assert (await _por_agente(servicio, guard, "preparar"))["success"] is False
        backend.assert_not_awaited()
    sin_backend = WryeBashPipelineService(stage6_options=_HEADLESS)
    assert (await _por_agente(sin_backend, guard, "preparar"))["reason"] == "Stage6HandlerNoDisponible"
    assert guard.pedidos == []


def test_toda_superficie_de_produccion_pasa_su_canal() -> None:
    """Enumera cada llamada que puede terminar construyendo: olvidarse el canal deja muerta a esa superficie."""
    medido: dict[str, list[bool]] = {}
    for archivo in sorted((_RAIZ / "sky_claw").rglob("*.py")):
        codigo = archivo.read_text(encoding="utf-8")
        if "ejecutar_fase_asistida(" not in codigo and "build_wrye_bash_pipeline(" not in codigo:
            continue
        for nodo in ast.walk(ast.parse(codigo)):
            if isinstance(nodo, ast.Call) and ast.unparse(nodo.func).split(".")[-1] in {
                "ejecutar_fase_asistida",
                "build_wrye_bash_pipeline",
            }:
                ruta = archivo.relative_to(_RAIZ).as_posix()
                medido.setdefault(ruta, []).append(any(k.arg == "aprobar_construccion" for k in nodo.keywords))

    assert medido == {
        "sky_claw/app/agent/tools/system_tools.py": [True],
        "sky_claw/app/modes/stage6_mode.py": [True],
        "sky_claw/app/orchestrator/dispatcher_dependencies.py": [True],
        "sky_claw/app/orchestrator/orchestration_composition.py": [True],
        "sky_claw/app/orchestrator/supervisor.py": [True],
    }


# --- Todo resultado queda registrado ---------------------------------------------------------------------------------


async def _aprueba(_perfil: str) -> None:
    return None


def _caso(opciones: Any = None, *, respuesta: Any = None, **llamada: Any) -> tuple[Any, Any, dict[str, Any]]:
    return opciones, respuesta, {"profile": "LAB", "aprobar_construccion": _aprueba, **llamada}


#: Un caso por cada ``reason`` que arma el enrutado. El ancla de abajo los compara contra el código fuente.
CASOS: dict[str, tuple[Any, Any, dict[str, Any]]] = {
    "FaseInvalida": _caso(fase="nada"),
    "Stage6ConfigInvalida": _caso({"mode": "inventado"}),
    "PerfilInvalido": _caso(profile=""),
    "EtapaPreviaFaltante": _caso(),
    "Stage6AgenteNoAutorizado": _caso({**_HEADLESS, "agent_opt_in": False}, from_agent=True),
    "Stage6PerfilNoAutorizado": _caso(profile="OTRO"),
    "Stage6HandlerNoDisponible": _caso(),
    "Stage6PerfilNoPreparado": _caso(),
    "HITLApprovalDenied": _caso(aprobar_construccion=None),
    "Stage6BackendError": _caso(respuesta={"side_effect": OSError("disco")}),
    "Stage6ResultadoInvalido": _caso(respuesta={"return_value": {"success": True, "message": "exit 0"}}),
    "Stage6ActivacionPendiente": _caso(),
}


def test_los_casos_cubren_cada_motivo_que_arma_el_enrutado() -> None:
    clase = next(
        n
        for n in ast.parse(pathlib.Path(wrye_bash_service.__file__).read_text(encoding="utf-8")).body
        if isinstance(n, ast.ClassDef) and n.name == "WryeBashPipelineService"
    )
    metodos = {"ejecutar_fase_asistida", "_rechazo_o_construccion_headless"}
    motivos = set()
    for metodo in clase.body:
        if not (isinstance(metodo, ast.AsyncFunctionDef) and metodo.name in metodos):
            continue
        for nodo in ast.walk(metodo):
            if isinstance(nodo, ast.Dict):
                motivos |= {
                    v.value
                    for k, v in zip(nodo.keys, nodo.values, strict=True)
                    if isinstance(k, ast.Constant) and k.value == "reason" and isinstance(v, ast.Constant)
                }
            if isinstance(nodo, ast.Call):
                motivos |= {
                    k.value.value for k in nodo.keywords if k.arg == "reason" and isinstance(k.value, ast.Constant)
                }
    assert motivos == set(CASOS)


@pytest.mark.parametrize("motivo", CASOS)
async def test_cada_resultado_deja_un_registro(
    motivo: str, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    opciones, respuesta, llamada = CASOS[motivo]
    servicio, _backend = _servicio(opciones, respuesta=respuesta)
    if motivo == "Stage6HandlerNoDisponible":
        servicio._headless_backend = None
    if motivo == "Stage6PerfilNoPreparado":
        monkeypatch.setattr(
            type(_backend), "para_aprobacion", AsyncMock(side_effect=ValueError("perfil distinto")), raising=False
        )
    if motivo == "EtapaPreviaFaltante":
        monkeypatch.setattr(WryeBashPipelineService, "_stage_guard", AsyncMock(return_value="falta LOOT"))

    with caplog.at_level(logging.INFO, logger=wrye_bash_service.__name__):
        resultado = await servicio.ejecutar_fase_asistida(**llamada)

    assert resultado["reason"] == motivo
    registros = [r.resultado_asistido for r in caplog.records if hasattr(r, "resultado_asistido")]
    assert [r["reason"] for r in registros] == [motivo]
    if motivo == "Stage6PerfilNoPreparado":
        _backend.assert_not_awaited()
        assert registros[0]["terminal_state"] == "not_started"
    if motivo == "Stage6ActivacionPendiente":
        assert registros[0]["build_success"] is True
        assert registros[0]["terminal_state"] == "confirmed"
