"""PR-4b1 (ADR 0019 §2.6): Synthesis desde el agente LLM como trabajo en segundo plano.

Propiedades del mecanismo, cada una con su ancla:

1. *Un recurso, una autoridad.* El agente no construye un ``SynthesisPipelineService`` propio: corre
   la MISMA entrada del dispatcher del supervisor que usa la GUI (``execute_synthesis_pipeline``), con
   su middleware, su sandbox en standalone (clon + HITL post-run), su raíz administrada en brokered y
   el HOLD. El bootloader publica esa entrada en ``AppContext`` recién con el supervisor listo.
2. *Fuera del round del router.* ``run_synthesis`` responde enseguida con un ``trabajo_id`` (el round
   corta a 120 s y una corrida dura más); uno a la vez; el resultado llega por ``notify_operator`` y se
   consulta con ``synthesis_status``.
3. *Fail-closed.* Sin gestor o sin la entrada publicada (p. ej. ``--mode telegram``) no se lanza nada.
   Un resultado que no es un objeto, o una excepción, es un fallo, nunca un éxito.
4. *Apagado.* ``AppContext`` registra el cierre del gestor; una corrida viva se cancela y no se admite
   otra durante el apagado.
"""

from __future__ import annotations

import ast
import asyncio
import json
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.agent.tools.synthesis_tools import (
    MOTIVO_SIN_ENTRADA,
    MOTIVO_SIN_GESTOR,
    TOOL_DEL_DISPATCHER,
    GestorDeTrabajosDeSynthesis,
    iniciar_run_synthesis,
    synthesis_status,
)

_RAIZ = pathlib.Path(__file__).resolve().parents[1]

_PERFIL_LISTO = {
    "success": True,
    "message": "",
    "activacion": {"disponible": True, "perfil_listo": True, "cambios_requeridos": []},
}


def _gestor(ejecutor: Any = None, *, notificar: Any = None) -> GestorDeTrabajosDeSynthesis:
    return GestorDeTrabajosDeSynthesis(proveedor_de_entrada=lambda: ejecutor, notificar=notificar)


# ---------------------------------------------------------------------------
# 1. Una autoridad: la entrada del dispatcher de la GUI
# ---------------------------------------------------------------------------


def test_la_tool_del_dispatcher_es_la_strategy_de_la_gui() -> None:
    from sky_claw.app.orchestrator.tool_strategies.execute_synthesis import ExecuteSynthesisPipelineStrategy

    assert ExecuteSynthesisPipelineStrategy.name == TOOL_DEL_DISPATCHER


async def test_la_corrida_reenvia_exactamente_los_parametros_a_la_entrada() -> None:
    # Arrange
    recibidos: list[dict[str, Any]] = []

    async def entrada(payload: dict[str, Any]) -> dict[str, Any]:
        recibidos.append(payload)
        return dict(_PERFIL_LISTO)

    gestor = _gestor(entrada)

    # Act
    respuesta = json.loads(await iniciar_run_synthesis(gestor, patcher_ids=["A", "B"], create_snapshot=False))
    await gestor.actual.tarea  # type: ignore[union-attr]

    # Assert
    assert respuesta["success"] is True
    assert recibidos == [{"patcher_ids": ["A", "B"], "create_snapshot": False}]
    assert gestor.actual is not None and gestor.actual.estado == "exitoso"


async def test_sin_patchers_explicitos_no_inventa_la_clave() -> None:
    """``None`` deja que el servicio use los patchers habilitados (contrato de ``execute_pipeline``)."""
    recibidos: list[dict[str, Any]] = []

    async def entrada(payload: dict[str, Any]) -> dict[str, Any]:
        recibidos.append(payload)
        return {"success": True, "message": ""}

    gestor = _gestor(entrada)
    await iniciar_run_synthesis(gestor, patcher_ids=None, create_snapshot=True)
    await gestor.actual.tarea  # type: ignore[union-attr]

    assert recibidos == [{"create_snapshot": True}]


# ---------------------------------------------------------------------------
# 2. Fuera del round, uno a la vez
# ---------------------------------------------------------------------------


async def test_responde_con_trabajo_id_antes_de_que_termine_la_corrida() -> None:
    liberar = asyncio.Event()

    async def entrada(_payload: dict[str, Any]) -> dict[str, Any]:
        await liberar.wait()
        return {"success": True, "message": ""}

    gestor = _gestor(entrada)

    respuesta = json.loads(await iniciar_run_synthesis(gestor, patcher_ids=None, create_snapshot=True))

    assert respuesta["success"] is True
    assert respuesta["estado"] == "en_curso"
    assert respuesta["trabajo_id"].startswith("synthesis-")
    liberar.set()
    await gestor.actual.tarea  # type: ignore[union-attr]


async def test_una_segunda_corrida_con_la_primera_viva_se_rechaza_sin_lanzar() -> None:
    liberar = asyncio.Event()
    llamadas = 0

    async def entrada(_payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal llamadas
        llamadas += 1
        await liberar.wait()
        return {"success": True, "message": ""}

    gestor = _gestor(entrada)
    primera = json.loads(await iniciar_run_synthesis(gestor, patcher_ids=None, create_snapshot=True))
    await asyncio.sleep(0)

    segunda = json.loads(await iniciar_run_synthesis(gestor, patcher_ids=None, create_snapshot=True))

    assert segunda["success"] is False
    assert segunda["trabajo_id"] == primera["trabajo_id"]
    assert llamadas == 1
    liberar.set()
    await gestor.actual.tarea  # type: ignore[union-attr]


async def test_al_terminar_registra_el_resultado_y_avisa_una_vez() -> None:
    notificar = AsyncMock()
    gestor = _gestor(AsyncMock(return_value={"success": False, "message": "boom"}), notificar=notificar)

    await iniciar_run_synthesis(gestor, patcher_ids=["A"], create_snapshot=True)
    await gestor.actual.tarea  # type: ignore[union-attr]

    assert gestor.actual is not None and gestor.actual.estado == "fallido"
    assert gestor.actual.resultado == {"success": False, "message": "boom"}
    notificar.assert_awaited_once()
    assert "boom" in notificar.await_args.args[0]


# ---------------------------------------------------------------------------
# 3. Fail-closed
# ---------------------------------------------------------------------------


async def test_sin_gestor_falla_cerrada() -> None:
    respuesta = json.loads(await iniciar_run_synthesis(None, patcher_ids=None, create_snapshot=True))

    assert respuesta == {"success": False, "message": MOTIVO_SIN_GESTOR}


async def test_sin_entrada_publicada_falla_cerrada_sin_crear_trabajo() -> None:
    gestor = _gestor(None)

    respuesta = json.loads(await iniciar_run_synthesis(gestor, patcher_ids=None, create_snapshot=True))

    assert respuesta == {"success": False, "message": MOTIVO_SIN_ENTRADA}
    assert gestor.actual is None


@pytest.mark.parametrize("devuelto", [None, "ok", ["success", True], 3])
async def test_un_resultado_que_no_es_un_objeto_es_fallido(devuelto: object) -> None:
    gestor = _gestor(AsyncMock(return_value=devuelto))

    await iniciar_run_synthesis(gestor, patcher_ids=None, create_snapshot=True)
    await gestor.actual.tarea  # type: ignore[union-attr]

    assert gestor.actual is not None and gestor.actual.estado == "fallido"
    assert gestor.actual.resultado is not None and gestor.actual.resultado["success"] is False


async def test_un_success_no_booleano_no_cuenta_como_exito() -> None:
    gestor = _gestor(AsyncMock(return_value={"success": "true", "message": ""}))

    await iniciar_run_synthesis(gestor, patcher_ids=None, create_snapshot=True)
    await gestor.actual.tarea  # type: ignore[union-attr]

    assert gestor.actual is not None and gestor.actual.estado == "fallido"


async def test_una_excepcion_de_la_corrida_es_fallida_y_se_avisa() -> None:
    notificar = AsyncMock()
    gestor = _gestor(AsyncMock(side_effect=RuntimeError("explotó")), notificar=notificar)

    await iniciar_run_synthesis(gestor, patcher_ids=None, create_snapshot=True)
    await gestor.actual.tarea  # type: ignore[union-attr]

    assert gestor.actual is not None and gestor.actual.estado == "fallido"
    notificar.assert_awaited_once()


async def test_un_aviso_que_falla_no_cambia_el_resultado() -> None:
    gestor = _gestor(AsyncMock(return_value=dict(_PERFIL_LISTO)), notificar=AsyncMock(side_effect=OSError("canal")))

    await iniciar_run_synthesis(gestor, patcher_ids=None, create_snapshot=True)
    await gestor.actual.tarea  # type: ignore[union-attr]

    assert gestor.actual is not None and gestor.actual.estado == "exitoso"


# ---------------------------------------------------------------------------
# 4. Apagado
# ---------------------------------------------------------------------------


async def test_cerrar_cancela_la_corrida_viva_y_no_admite_otra() -> None:
    iniciada = asyncio.Event()

    async def entrada(_payload: dict[str, Any]) -> dict[str, Any]:
        iniciada.set()
        await asyncio.Event().wait()
        return {"success": True, "message": ""}

    notificar = AsyncMock()
    gestor = _gestor(entrada, notificar=notificar)
    await iniciar_run_synthesis(gestor, patcher_ids=None, create_snapshot=True)
    await iniciada.wait()

    await gestor.cerrar()
    despues = json.loads(await iniciar_run_synthesis(gestor, patcher_ids=None, create_snapshot=True))

    assert gestor.actual is not None and gestor.actual.estado == "cancelado"
    notificar.assert_awaited_once()
    assert despues["success"] is False


async def test_cerrar_sin_trabajos_no_hace_nada() -> None:
    await _gestor(None).cerrar()


# ---------------------------------------------------------------------------
# synthesis_status: el resultado es consultable sin canal de avisos
# ---------------------------------------------------------------------------


async def test_estado_sin_gestor_falla_cerrada() -> None:
    assert json.loads(await synthesis_status(None)) == {"success": False, "message": MOTIVO_SIN_GESTOR}


async def test_estado_devuelve_el_ultimo_resultado() -> None:
    gestor = _gestor(AsyncMock(return_value={"success": False, "message": "boom"}))
    await iniciar_run_synthesis(gestor, patcher_ids=["A"], create_snapshot=True)
    await gestor.actual.tarea  # type: ignore[union-attr]

    estado = json.loads(await synthesis_status(gestor))

    assert estado["success"] is True
    assert estado["trabajo"]["estado"] == "fallido"
    assert estado["trabajo"]["resultado"]["message"] == "boom"
    assert estado["trabajo"]["parametros"] == {"patcher_ids": ["A"], "create_snapshot": True}


async def test_estado_sin_trabajos_lo_dice_sin_fallar() -> None:
    estado = json.loads(await synthesis_status(_gestor(None)))

    assert estado == {"success": True, "message": "", "trabajo": None}


# ---------------------------------------------------------------------------
# Registry LLM
# ---------------------------------------------------------------------------


def _registry(tmp_path: pathlib.Path, **cambios: Any) -> Any:
    from sky_claw.app.agent.tools import AsyncToolRegistry

    kwargs: dict[str, Any] = {
        "registry": MagicMock(),
        "mo2": MagicMock(),
        "sync_engine": MagicMock(),
    }
    kwargs.update(cambios)
    return AsyncToolRegistry(**kwargs)


async def test_el_registry_lanza_run_synthesis_con_los_parametros_validados(tmp_path: pathlib.Path) -> None:
    recibidos: list[dict[str, Any]] = []

    async def entrada(payload: dict[str, Any]) -> dict[str, Any]:
        recibidos.append(payload)
        return {"success": True, "message": ""}

    gestor = _gestor(entrada)
    registry = _registry(tmp_path, synthesis_jobs=gestor)

    respuesta = json.loads(await registry.execute("run_synthesis", {"patcher_ids": ["A"], "create_snapshot": False}))
    await gestor.actual.tarea  # type: ignore[union-attr]

    assert respuesta["success"] is True
    assert recibidos == [{"patcher_ids": ["A"], "create_snapshot": False}]


@pytest.mark.parametrize(
    "params",
    [
        {"patcher_ids": []},
        {"patcher_ids": ["../escape"]},
        {"patcher_ids": "A"},
        {"create_snapshot": "si"},
        {"patcher_ids": ["A"], "extra": 1},
    ],
)
async def test_el_registry_rechaza_parametros_invalidos_sin_lanzar(tmp_path: pathlib.Path, params: dict) -> None:
    entrada = AsyncMock(return_value={"success": True, "message": ""})
    gestor = _gestor(entrada)
    registry = _registry(tmp_path, synthesis_jobs=gestor)

    with pytest.raises(Exception):  # noqa: B017 -- la validación del registry lanza su propio error
        await registry.execute("run_synthesis", params)

    entrada.assert_not_awaited()
    assert gestor.actual is None


def test_el_registry_expone_run_synthesis_y_synthesis_status(tmp_path: pathlib.Path) -> None:
    registry = _registry(tmp_path)

    assert {"run_synthesis", "synthesis_status"} <= set(registry.tools)
    assert "synthesis_status" in registry.tools["run_synthesis"].description


# ---------------------------------------------------------------------------
# Cadena productiva (censos AST)
# ---------------------------------------------------------------------------


def _llamadas(arbol: ast.AST, nombre: str) -> list[ast.Call]:
    return [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call)
        and (nodo.func.id if isinstance(nodo.func, ast.Name) else getattr(nodo.func, "attr", None)) == nombre
    ]


def test_todo_registry_productivo_recibe_el_gestor_y_su_cierre_esta_registrado() -> None:
    constructores: dict[str, list[ast.Call]] = {}
    for ruta in sorted((_RAIZ / "sky_claw").rglob("*.py")):
        llamadas = _llamadas(ast.parse(ruta.read_text(encoding="utf-8")), "AsyncToolRegistry")
        if llamadas:
            constructores[ruta.relative_to(_RAIZ).as_posix()] = llamadas

    assert set(constructores) == {"sky_claw/app_context.py"}
    for llamadas in constructores.values():
        for llamada in llamadas:
            assert "synthesis_jobs" in {k.arg for k in llamada.keywords}

    arbol = ast.parse((_RAIZ / "sky_claw" / "app_context.py").read_text(encoding="utf-8"))
    assert _llamadas(arbol, "GestorDeTrabajosDeSynthesis"), "el AppContext no construye el gestor"
    cierres = [
        llamada
        for llamada in _llamadas(arbol, "_push_startup_cleanup")
        if llamada.args
        and isinstance(llamada.args[0], ast.Attribute)
        and llamada.args[0].attr == "cerrar"
        and ast.unparse(llamada.args[0].value) == "synthesis_jobs"
    ]
    assert len(cierres) == 1, "el cierre del gestor de Synthesis no está registrado en el cleanup"


def test_el_bootloader_publica_la_entrada_del_dispatcher_con_el_supervisor_listo() -> None:
    """La entrada se publica DESPUÉS de ``esperar_listo`` y apunta a la strategy de la GUI."""
    arbol = ast.parse((_RAIZ / "sky_claw" / "app" / "gui" / "_bootloader.py").read_text(encoding="utf-8"))
    publicaciones = _llamadas(arbol, "publicar_entrada_de_synthesis")
    assert len(publicaciones) == 1, "el bootloader debe publicar la entrada de Synthesis una sola vez"

    funcion = next(
        f for f in ast.walk(arbol) if isinstance(f, ast.AsyncFunctionDef) and publicaciones[0] in list(ast.walk(f))
    )
    texto = ast.unparse(funcion)
    assert texto.index("esperar_listo") < texto.index("publicar_entrada_de_synthesis")
    # Publica EL supervisor del composition root; la ligadura a la strategy la ancla el test de abajo.
    assert [ast.unparse(a) for a in publicaciones[0].args] == ["supervisor"]


async def test_la_entrada_publicada_corre_el_dispatcher_del_supervisor() -> None:
    from sky_claw.app_context import AppContext

    ctx = object.__new__(AppContext)
    ctx.entrada_de_synthesis = None
    supervisor = MagicMock()
    supervisor.dispatch_tool = AsyncMock(return_value={"success": True, "message": ""})

    ctx.publicar_entrada_de_synthesis(supervisor)
    resultado = await ctx.entrada_de_synthesis({"create_snapshot": True})

    supervisor.dispatch_tool.assert_awaited_once_with(TOOL_DEL_DISPATCHER, {"create_snapshot": True})
    assert resultado == {"success": True, "message": ""}


def test_sanear_el_contexto_retira_la_entrada_de_synthesis() -> None:
    arbol = ast.parse((_RAIZ / "sky_claw" / "app_context.py").read_text(encoding="utf-8"))
    funcion = next(
        n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef) and n.name == "_sanitize_full_references"
    )
    asignados = {ast.unparse(t) for n in ast.walk(funcion) if isinstance(n, ast.Assign) for t in n.targets}

    assert "self.entrada_de_synthesis" in asignados


# ---------------------------------------------------------------------------
# Review Codex #1045 (P1): el trabajo se cierra ANTES de cancelar el supervisor
# ---------------------------------------------------------------------------


def test_stop_cierra_los_trabajos_de_synthesis_antes_de_cancelar_las_tasks_de_fondo() -> None:
    """La corrida usa el dispatcher, el journal y los locks DEL SUPERVISOR (task de fondo que los cierra al
    cancelarse): igual que la etapa 9, su gestor se cierra primero."""
    arbol = ast.parse((_RAIZ / "sky_claw" / "app_context.py").read_text(encoding="utf-8"))
    stop = next(n for n in ast.walk(arbol) if isinstance(n, ast.AsyncFunctionDef) and n.name == "stop")
    texto = ast.unparse(stop)

    assert "self._cerrar_trabajos_de_synthesis()" in texto
    assert texto.index("self._cerrar_trabajos_de_synthesis()") < texto.index("background_task.cancel()")
    assert texto.index("self._cerrar_trabajos_de_lods()") < texto.index("background_task.cancel()")


async def test_cerrar_trabajos_de_synthesis_cancela_la_corrida_y_tolera_ausencia() -> None:
    from sky_claw.app_context import AppContext

    ctx = object.__new__(AppContext)
    ctx._startup_shutdown_timeout_s = 1.0
    ctx.synthesis_jobs = None
    assert await ctx._cerrar_trabajos_de_synthesis() is None

    gestor = MagicMock()
    gestor.cerrar = AsyncMock()
    ctx.synthesis_jobs = gestor
    assert await ctx._cerrar_trabajos_de_synthesis() is None
    gestor.cerrar.assert_awaited_once()


async def test_cerrar_trabajos_de_synthesis_devuelve_el_timeout_sin_abortar() -> None:
    from sky_claw.app_context import AppContext

    ctx = object.__new__(AppContext)
    # >= 0.1 s: el runner de Windows pausa más de 10 ms (ancla test_tiempos_de_tests_invariant).
    ctx._startup_shutdown_timeout_s = 0.2

    async def colgado() -> None:
        await asyncio.Event().wait()

    gestor = MagicMock()
    gestor.cerrar = colgado
    ctx.synthesis_jobs = gestor

    resultado = await ctx._cerrar_trabajos_de_synthesis()

    assert isinstance(resultado, TimeoutError)


# ---------------------------------------------------------------------------
# Review Codex #1045 (P2): el estado entra en el límite del router
# ---------------------------------------------------------------------------


async def test_el_estado_acota_la_salida_de_consola_y_conserva_el_veredicto() -> None:
    from sky_claw.app.agent.router import MAX_TOOL_RESULT_CHARS

    resultado = {
        "success": False,
        "message": "falló el patcher X",
        "stdout": "linea de consola\n" * 5000,
        "stderr": "error\n" * 5000,
        "output_esps": [f"Synthesis_{i}.esp" for i in range(200)],
        "errors": [f"e{i}" * 50 for i in range(100)],
        "sandbox": {"promoted": False, "decision": "denied"},
        "reason": "SandboxRollbackFailed",
    }
    gestor = _gestor(AsyncMock(return_value=resultado))
    await iniciar_run_synthesis(gestor, patcher_ids=None, create_snapshot=True)
    await gestor.actual.tarea  # type: ignore[union-attr]

    crudo = await synthesis_status(gestor)
    estado = json.loads(crudo)["trabajo"]["resultado"]

    assert len(crudo) < MAX_TOOL_RESULT_CHARS
    assert estado["success"] is False
    assert estado["message"] == "falló el patcher X"
    assert estado["sandbox"] == {"promoted": False, "decision": "denied"}
    assert estado["reason"] == "SandboxRollbackFailed"
    assert "stdout" not in estado and "stderr" not in estado
    assert estado["output_esps_total"] == 200


# ---------------------------------------------------------------------------
# Review CodeRabbit #1045 (Major): la respuesta COMPLETA entra en el límite del router
# ---------------------------------------------------------------------------


async def test_el_estado_completo_entra_en_el_limite_del_router_en_el_peor_caso() -> None:
    """Peor caso admitido por el schema y el servicio: 64 ids de 128, errores y ESPs de 600, dicts anidados.

    El router corta POR POSICIÓN y deja JSON inválido: el presupuesto es de la respuesta entera, no por valor.
    """
    from sky_claw.app.agent.router import MAX_TOOL_RESULT_CHARS

    ids = [f"{i:02d}" + "p" * 126 for i in range(64)]
    resultado = {
        "success": False,
        "message": "m" * 5000,
        "reason": "SandboxRollbackFailed",
        "output_esp": "o" * 5000,
        "output_esps": ["E" * 900 for _ in range(50)],
        "errors": ["x" * 900 for _ in range(50)],
        "sandbox": {"promoted": False, "decision": "denied", "detalle": "d" * 5000, "rutas": ["r" * 900] * 50},
        "activacion": {"estado": "pendiente", "notas": ["n" * 900] * 50},
    }
    gestor = _gestor(AsyncMock(return_value=resultado))
    await iniciar_run_synthesis(gestor, patcher_ids=ids, create_snapshot=True)
    await gestor.actual.tarea  # type: ignore[union-attr]

    crudo = await synthesis_status(gestor)

    assert len(crudo) <= MAX_TOOL_RESULT_CHARS
    trabajo = json.loads(crudo)["trabajo"]
    estado = trabajo["resultado"]
    assert trabajo["estado"] == "fallido"
    assert estado["success"] is False
    assert estado["reason"] == "SandboxRollbackFailed"
    assert estado["sandbox"]["promoted"] is False and estado["sandbox"]["decision"] == "denied"
    assert estado["errors_total"] == 50 and estado["output_esps_total"] == 50
    assert trabajo["parametros"]["patcher_ids_total"] == 64


async def test_un_estado_que_ya_entra_no_se_poda() -> None:
    gestor = _gestor(AsyncMock(return_value={"success": True, "message": "", "errors": ["e1", "e2"]}))
    await iniciar_run_synthesis(gestor, patcher_ids=["a", "b"], create_snapshot=False)
    await gestor.actual.tarea  # type: ignore[union-attr]

    trabajo = json.loads(await synthesis_status(gestor))["trabajo"]

    assert trabajo["resultado"]["errors"] == ["e1", "e2"]
    assert trabajo["parametros"]["patcher_ids"] == ["a", "b"]


async def test_si_ni_el_escalon_mas_chico_entra_queda_el_veredicto_minimo() -> None:
    from sky_claw.app.agent.tools.synthesis_tools import _estado_serializado

    gestor = _gestor(
        AsyncMock(return_value={"success": False, "reason": "SandboxRollbackFailed", "message": "m" * 900})
    )
    await iniciar_run_synthesis(gestor, patcher_ids=None, create_snapshot=True)
    await gestor.actual.tarea  # type: ignore[union-attr]

    crudo = _estado_serializado(gestor.actual, limite=200)
    trabajo = json.loads(crudo)["trabajo"]

    assert trabajo["detalle_omitido"] is True
    assert trabajo["estado"] == "fallido"
    assert trabajo["resultado"]["success"] is False
    assert trabajo["resultado"]["reason"] == "SandboxRollbackFailed"
