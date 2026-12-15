"""Una sola definición del comando «ordenar con LOOT» para la GUI y el agente LLM.

Propiedad del mecanismo: *lo que el operador aprueba es lo que se ejecuta solo si las DOS
superficies capturan la atestación VFS antes de la espera humana, la limpian siempre y le muestran
el mismo texto*. La GUI lo hacía (``HitlGateMiddleware`` → ``prepare_for_approval``); el agente
pedía aprobación sin capturarla, así que el fingerprint se tomaba después de la espera.

Las recetas enumeran las dos superficies (``SUPERFICIES`` congelado por igualdad): una superficie
nueva sin receta rompe el ancla.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import MagicMock

import pytest

from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.comandos import ordenar_loot
from sky_claw.app.core.models import LootExecutionParams
from sky_claw.app.orchestrator.tool_strategies.execute_loot_sorting import ExecuteLootSortingStrategy
from sky_claw.app.orchestrator.tool_strategies.middleware import HitlGateMiddleware
from sky_claw.app.security.hitl import Decision

PERFIL = "PerfilSesion"


class _Servicio:
    """Doble del ``LootSortingService`` que anota el orden de los pasos en un diario compartido."""

    def __init__(self, diario: list[str]) -> None:
        self.diario = diario
        self.params: list[LootExecutionParams] = []

    async def prepare_vfs_attestation(self, params: LootExecutionParams) -> None:
        self.diario.append("preparar")
        self.params.append(params)

    def clear_vfs_attestation(self, params: LootExecutionParams) -> None:
        self.diario.append("limpiar")

    async def sort_load_order(self, params: LootExecutionParams) -> dict[str, Any]:
        self.diario.append("ordenar")
        self.params.append(params)
        return {"success": True, "message": ""}


class _Guard:
    def __init__(self, diario: list[str], decision: Decision) -> None:
        self.diario = diario
        self.decision = decision
        self.detalles: list[str] = []

    async def request_approval(self, **kwargs: Any) -> Decision:
        self.diario.append("aprobar")
        self.detalles.append(kwargs["detail"])
        return self.decision


async def _receta_gui(tmp_path: pathlib.Path, servicio: _Servicio, guard: _Guard) -> None:
    estrategia = ExecuteLootSortingStrategy(servicio, lambda: PERFIL)  # type: ignore[arg-type]

    async def siguiente() -> dict[str, Any]:
        return await estrategia.execute({"update_masterlist": False})

    await HitlGateMiddleware(guard)(estrategia, {"update_masterlist": False}, siguiente)  # type: ignore[arg-type]


async def _receta_agente(tmp_path: pathlib.Path, servicio: _Servicio, guard: _Guard) -> None:
    mo2 = MagicMock()
    mo2.root = tmp_path
    mo2.data_root = tmp_path
    reg = AsyncToolRegistry(
        registry=MagicMock(),
        mo2=mo2,
        sync_engine=MagicMock(),
        hitl=guard,
        lock_manager=MagicMock(),
        loot_service=servicio,
        mo2_profile=PERFIL,
    )
    json.loads(await reg.execute(ordenar_loot.NOMBRE_AGENTE, {}))


RECETAS: dict[str, Callable[[pathlib.Path, _Servicio, _Guard], Awaitable[None]]] = {
    "gui": _receta_gui,
    "agente": _receta_agente,
}
SUPERFICIES = {"gui", "agente"}


def test_las_superficies_estan_congeladas_y_cada_una_tiene_receta() -> None:
    assert set(RECETAS) == SUPERFICIES


def test_los_nombres_de_cada_superficie_salen_de_la_definicion() -> None:
    assert (ordenar_loot.NOMBRE_GUI, ordenar_loot.NOMBRE_AGENTE) == ("execute_loot_sorting", "run_loot_sort")
    assert ExecuteLootSortingStrategy.name == ordenar_loot.NOMBRE_GUI


@pytest.mark.parametrize("superficie", sorted(SUPERFICIES))
async def test_la_atestacion_se_captura_antes_de_la_espera_y_se_limpia_al_final(
    tmp_path: pathlib.Path, superficie: str
) -> None:
    diario: list[str] = []
    servicio = _Servicio(diario)

    await RECETAS[superficie](tmp_path, servicio, _Guard(diario, Decision.APPROVED))

    assert diario == ["preparar", "aprobar", "ordenar", "limpiar"]
    assert {p.profile_name for p in servicio.params} == {PERFIL}


@pytest.mark.parametrize("superficie", sorted(SUPERFICIES))
async def test_si_el_operador_deniega_no_ordena_y_limpia_igual(tmp_path: pathlib.Path, superficie: str) -> None:
    diario: list[str] = []

    await RECETAS[superficie](tmp_path, _Servicio(diario), _Guard(diario, Decision.DENIED))

    assert diario == ["preparar", "aprobar", "limpiar"]


async def test_el_operador_lee_lo_mismo_desde_la_gui_y_desde_el_agente(tmp_path: pathlib.Path) -> None:
    textos: dict[str, str] = {}
    for superficie, receta in RECETAS.items():
        diario: list[str] = []
        guard = _Guard(diario, Decision.DENIED)
        await receta(tmp_path, _Servicio(diario), guard)
        [textos[superficie]] = guard.detalles
    assert textos["gui"] == textos["agente"]
    assert PERFIL in textos["gui"]


def test_el_perfil_explicito_gana_y_no_se_consulta_el_de_la_sesion() -> None:
    def no_llamar() -> str:
        raise AssertionError("no debía consultarse el perfil de la sesión")

    params = ordenar_loot.armar_parametros({"profile_name": "Otro"}, no_llamar)

    assert params.profile_name == "Otro"
    assert ordenar_loot.armar_parametros({}, lambda: PERFIL).profile_name == PERFIL


def test_el_agente_no_descarga_masterlist() -> None:
    assert ordenar_loot.parametros_del_agente(PERFIL) == LootExecutionParams(
        profile_name=PERFIL, update_masterlist=False
    )


class _ServicioQueNoPrepara(_Servicio):
    async def prepare_vfs_attestation(self, params: LootExecutionParams) -> None:
        self.diario.append("preparar")
        raise FileNotFoundError("modlist.txt")


async def test_si_la_preparacion_falla_el_agente_sigue_como_antes_y_limpia(tmp_path: pathlib.Path) -> None:
    # El sort reconstruye la atestación y su preflight devuelve el error canónico: un fallo de la
    # preparación no se convierte en un error crudo que esconda ese mensaje.
    diario: list[str] = []

    await _receta_agente(tmp_path, _ServicioQueNoPrepara(diario), _Guard(diario, Decision.APPROVED))

    assert diario == ["preparar", "aprobar", "ordenar", "limpiar"]


# --- H-6: al operador no se le pregunta por una corrida que el backend no puede servir ---------------


async def _servicio_sin_backend(tmp_path: pathlib.Path) -> Any:
    """Servicio real que exige VFS sin broker: la guardia F8 rechaza el runner, LOOT no puede correr."""
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.local.tools.loot_service import LootSortingService

    snapshots = FileSnapshotManager(snapshot_dir=tmp_path / "snapshots")
    await snapshots.initialize()
    return LootSortingService(snapshot_manager=snapshots, require_vfs=True)


async def _sin_backend_gui(tmp_path: pathlib.Path, guard: _Guard) -> dict[str, Any]:
    from sky_claw.app.orchestrator.orchestration_composition import build_orchestration_composition

    composicion = build_orchestration_composition(
        scraper=MagicMock(),
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        journal=MagicMock(),
        path_resolver=MagicMock(),
        path_validator=MagicMock(),
        event_bus=MagicMock(),
        profile_name=PERFIL,
        hitl_guard=guard,
        loot_runner=None,
        require_vfs=False,
        patch_advisor_llm=None,
        grass_runtime_deps_provider=MagicMock(),
        plugin_limit_guard=MagicMock(),
        scan_asset_conflicts=MagicMock(),
        scan_asset_conflicts_json=MagicMock(),
        loot_service=await _servicio_sin_backend(tmp_path),
    )
    return await composicion.tool_dispatcher.dispatch(ordenar_loot.NOMBRE_GUI, {})


async def _sin_backend_agente(tmp_path: pathlib.Path, guard: _Guard) -> dict[str, Any]:
    mo2 = MagicMock()
    mo2.root = tmp_path
    mo2.data_root = tmp_path
    reg = AsyncToolRegistry(
        registry=MagicMock(),
        mo2=mo2,
        sync_engine=MagicMock(),
        hitl=guard,
        lock_manager=MagicMock(),
        loot_service=await _servicio_sin_backend(tmp_path),
        mo2_profile=PERFIL,
    )
    resultado: dict[str, Any] = json.loads(await reg.execute(ordenar_loot.NOMBRE_AGENTE, {}))
    return resultado


SIN_BACKEND: dict[str, Callable[[pathlib.Path, _Guard], Awaitable[dict[str, Any]]]] = {
    "gui": _sin_backend_gui,
    "agente": _sin_backend_agente,
}


def test_las_recetas_sin_backend_cubren_las_mismas_superficies() -> None:
    assert set(SIN_BACKEND) == SUPERFICIES


@pytest.mark.parametrize("superficie", sorted(SUPERFICIES))
async def test_sin_backend_no_se_le_pregunta_al_operador(tmp_path: pathlib.Path, superficie: str) -> None:
    diario: list[str] = []
    guard = _Guard(diario, Decision.APPROVED)

    resultado = await SIN_BACKEND[superficie](tmp_path, guard)

    assert diario == [], "se le preguntó al operador por una corrida que el backend no puede servir"
    texto = json.dumps(resultado, ensure_ascii=False)
    assert "F8 guard" in texto, "el operador tiene que leer por qué no corre"


# --- H-6 (resto): broker en cuarentena, sin bridge de MO2 o sin broker -----------------------------------
#
# Propiedad: *al operador no se le pregunta por una corrida que el backend va a rechazar, y el rechazo llega
# con la misma forma tipada que si hubiera corrido*. Se conoce antes de preguntar en tres casos: la
# instancia en cuarentena (también si entra en cuarentena MIENTRAS se espera al bridge), el bridge de MO2
# sin conectar (MO2 cerrado o bundle viejo) y la guardia F8 permanente que ``AppContext`` inyecta cuando
# no hay broker. Es la misma pregunta que DynDOLOD se hace en ``preflight_backend``.
#
# Las superficies se enumeran desde el CÓDIGO: ``CALLERS_DEL_SORT`` congela por igualdad los sitios de
# producción que llaman a ``sort_load_order`` (censo por AST), y cada uno tiene que ser una superficie con
# receta. Un caller nuevo rompe el ancla hasta que se le escribe su receta.

#: Sitio de producción (archivo, función) que llama a ``sort_load_order`` → superficie que lo ejerce.
CALLERS_DEL_SORT: dict[tuple[str, str], str] = {
    ("sky_claw/app/orchestrator/tool_strategies/execute_loot_sorting.py", "execute"): "gui",
    ("sky_claw/app/agent/tools/system_tools.py", "_ordenar_con_aprobacion"): "agente",
}


def _censo_de_callers_del_sort() -> set[tuple[str, str]]:
    import ast

    raiz = pathlib.Path(__file__).resolve().parents[1]
    encontrados: set[tuple[str, str]] = set()
    for archivo in sorted((raiz / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for funcion in ast.walk(arbol):
            if not isinstance(funcion, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for nodo in ast.walk(funcion):
                if (
                    isinstance(nodo, ast.Call)
                    and isinstance(nodo.func, ast.Attribute)
                    and nodo.func.attr == "sort_load_order"
                ):
                    encontrados.add((archivo.relative_to(raiz).as_posix(), funcion.name))
    return encontrados


def test_los_callers_del_sort_son_los_congelados_y_cada_uno_es_una_superficie_con_receta() -> None:
    assert _censo_de_callers_del_sort() == set(CALLERS_DEL_SORT), (
        "cambió el conjunto de sitios que llaman a sort_load_order: escribí su receta H-6"
    )
    assert set(CALLERS_DEL_SORT.values()) == SUPERFICIES
    assert set(BACKEND) == SUPERFICIES
    assert set(RECETAS) == SUPERFICIES


class _Broker:
    """Doble del ``VfsExecutionBroker``: los dos atributos que se consultan antes de preguntar y ``submit``."""

    def __init__(
        self, *, cuarentena: str | None = None, bridge_conectado: bool = True, cuarentena_al_esperar: str | None = None
    ) -> None:
        self.quarantine_reason = cuarentena
        self._bridge_conectado = bridge_conectado
        self._cuarentena_al_esperar = cuarentena_al_esperar
        self.esperas = 0
        self.preparaciones = 0
        self.remitidos = 0

    async def wait_until_ready(self) -> None:
        from sky_claw.local.mo2.vfs_broker import VfsBrokerError

        self.esperas += 1
        if self._cuarentena_al_esperar is not None:
            # El productor real de cuarentena corre en el loop mientras se espera al bridge.
            self.quarantine_reason = self._cuarentena_al_esperar
        if not self._bridge_conectado:
            raise VfsBrokerError("MO2 bridge no se conectó al broker: abrí MO2")

    async def submit(self, *args: Any, **kwargs: Any) -> Any:
        self.remitidos += 1
        raise AssertionError("no se tendría que remitir un job")


def _runner_con_broker(tmp_path: pathlib.Path, broker: _Broker) -> Any:
    """El runner productivo (``BrokeredLootRunner``) sobre el doble del broker."""
    from sky_claw.local.mo2.brokered_loot import BrokeredLootRunner

    class _Runner(BrokeredLootRunner):
        # La atestación no es lo que se prueba acá: se cuenta, sin leer un MO2 real.
        async def prepare_attestation(self) -> Any:
            broker.preparaciones += 1
            return None

    (tmp_path / "game").mkdir()
    loot = tmp_path / "LOOT" / "LOOT.exe"
    loot.parent.mkdir()
    loot.write_bytes(b"")
    return _Runner(
        broker=broker,
        instance_id="instancia",
        data_root=tmp_path / "mo2",
        profile=PERFIL,
        game_data_dir=tmp_path / "game" / "Data",
        loot_exe=loot,
        timeout=5,
        mutation_targets=lambda: (),
        loot_data_path=tmp_path / "loot-data",
    )


def _guardia_f8_del_arranque(tmp_path: pathlib.Path, broker: _Broker) -> Any:
    """Lo que ``AppContext`` inyecta cuando no hay broker (falta ``ModOrganizer.exe``): la guardia F8 permanente."""
    from sky_claw.local.mo2.brokered_loot import build_vfs_loot_runner

    return build_vfs_loot_runner(
        broker=None, instance_id=None, data_root=tmp_path, game_path=tmp_path, loot_exe=None, profile=PERFIL
    )


def _guardia_rearmable_que_sigue_sin_loot(tmp_path: pathlib.Path, broker: _Broker) -> Any:
    """Broker vivo pero LOOT sin rutas al arrancar: ``AppContext`` inyecta la guardia REARMABLE, y sigue sin LOOT."""
    from sky_claw.local.mo2.brokered_loot import VfsRequiredLootRunner

    def reconstruir(perfil: str) -> Any:
        return VfsRequiredLootRunner("F8 guard: faltan rutas verificadas de Skyrim o LOOT para ejecutar bajo USVFS.")

    return VfsRequiredLootRunner("F8 guard: faltaban rutas al arrancar.").rearmable(reconstruir, perfil=PERFIL)


def _guardia_rearmable_que_rearma_sobre(tmp_path: pathlib.Path, broker: _Broker) -> Any:
    """La guardia rearmable encuentra LOOT al ordenar, pero el broker no puede servir (MO2 cerrado)."""
    from sky_claw.local.mo2.brokered_loot import VfsRequiredLootRunner

    productivo = _runner_con_broker(tmp_path, broker)
    return VfsRequiredLootRunner("F8 guard: faltaban rutas al arrancar.").rearmable(
        lambda perfil: productivo, perfil=PERFIL
    )


#: Backends que no pueden servir: (cómo se arma el runner, el broker, lo que el operador tiene que leer).
BACKENDS_QUE_NO_SIRVEN: dict[str, tuple[Callable[[pathlib.Path, _Broker], Any], Callable[[], _Broker], str]] = {
    "cuarentena": (_runner_con_broker, lambda: _Broker(cuarentena="lock huérfano"), "cuarentena"),
    "sin_bridge": (_runner_con_broker, lambda: _Broker(bridge_conectado=False), "abrí MO2"),
    # Precedencia: la cuarentena es estado local y se mira primero, sin gastar el plazo del bridge.
    "cuarentena_y_sin_bridge": (
        _runner_con_broker,
        lambda: _Broker(cuarentena="lock huérfano", bridge_conectado=False),
        "cuarentena",
    ),
    "cuarentena_durante_la_espera": (
        _runner_con_broker,
        lambda: _Broker(cuarentena_al_esperar="terminalidad desconocida"),
        "cuarentena",
    ),
    "guardia_f8_sin_broker": (_guardia_f8_del_arranque, _Broker, "F8 guard"),
    "guardia_rearmable_sin_loot": (_guardia_rearmable_que_sigue_sin_loot, _Broker, "faltan rutas"),
    "guardia_rearmable_sin_bridge": (
        _guardia_rearmable_que_rearma_sobre,
        lambda: _Broker(bridge_conectado=False),
        "abrí MO2",
    ),
}


async def _servicio(tmp_path: pathlib.Path, runner: Any) -> Any:
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.local.tools.loot_service import LootSortingService

    snapshots = FileSnapshotManager(snapshot_dir=tmp_path / "snapshots")
    await snapshots.initialize()
    return LootSortingService(snapshot_manager=snapshots, loot_runner=runner, require_vfs=True)


async def _backend_gui(servicio: Any, guard: _Guard) -> dict[str, Any]:
    """El dispatcher REAL de la GUI (gate HITL + wrapping de errores), como lo arma la composición."""
    from sky_claw.app.orchestrator.orchestration_composition import build_orchestration_composition

    composicion = build_orchestration_composition(
        scraper=MagicMock(),
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        journal=MagicMock(),
        path_resolver=MagicMock(),
        path_validator=MagicMock(),
        event_bus=MagicMock(),
        profile_name=PERFIL,
        hitl_guard=guard,
        loot_runner=None,
        require_vfs=False,
        patch_advisor_llm=None,
        grass_runtime_deps_provider=MagicMock(),
        plugin_limit_guard=MagicMock(),
        scan_asset_conflicts=MagicMock(),
        scan_asset_conflicts_json=MagicMock(),
        loot_service=servicio,
    )
    return await composicion.tool_dispatcher.dispatch(ordenar_loot.NOMBRE_GUI, {})


async def _backend_agente(servicio: Any, guard: _Guard) -> dict[str, Any]:
    mo2 = MagicMock()
    mo2.root = pathlib.Path(".")
    mo2.data_root = pathlib.Path(".")
    reg = AsyncToolRegistry(
        registry=MagicMock(),
        mo2=mo2,
        sync_engine=MagicMock(),
        hitl=guard,
        lock_manager=MagicMock(),
        loot_service=servicio,
        mo2_profile=PERFIL,
    )
    resultado: dict[str, Any] = json.loads(await reg.execute(ordenar_loot.NOMBRE_AGENTE, {}))
    return resultado


BACKEND: dict[str, Callable[[Any, _Guard], Awaitable[dict[str, Any]]]] = {
    "gui": _backend_gui,
    "agente": _backend_agente,
}


@pytest.mark.parametrize("motivo", sorted(BACKENDS_QUE_NO_SIRVEN))
@pytest.mark.parametrize("superficie", sorted(SUPERFICIES))
async def test_si_el_backend_no_puede_servir_no_se_pregunta_y_el_fallo_llega_tipado(
    tmp_path: pathlib.Path, superficie: str, motivo: str
) -> None:
    armar_runner, armar_broker, esperado = BACKENDS_QUE_NO_SIRVEN[motivo]
    broker = armar_broker()
    servicio = await _servicio(tmp_path, armar_runner(tmp_path, broker))
    diario: list[str] = []
    guard = _Guard(diario, Decision.APPROVED)

    resultado = await BACKEND[superficie](servicio, guard)

    assert diario == [], "se le preguntó al operador por una corrida que el backend va a rechazar"
    assert broker.remitidos == 0
    assert broker.preparaciones == 0, "se preparó la atestación de una corrida que no va a correr"
    assert resultado.get("success") is False
    # La misma forma tipada que si hubiera corrido: la lee el panel de LOOT de la GUI y el agente.
    assert resultado.get("failure_reason") == "precondition_failed"
    assert esperado in str(resultado.get("message")), "el operador tiene que leer por qué no corre"


@pytest.mark.parametrize("superficie", sorted(SUPERFICIES))
async def test_la_cuarentena_se_mira_antes_que_el_bridge(tmp_path: pathlib.Path, superficie: str) -> None:
    broker = _Broker(cuarentena="lock huérfano", bridge_conectado=False)
    servicio = await _servicio(tmp_path, _runner_con_broker(tmp_path, broker))

    await BACKEND[superficie](servicio, _Guard([], Decision.APPROVED))

    assert broker.esperas == 0, "se gastó el plazo del bridge para enterarse de una cuarentena ya conocida"


async def test_preflights_superpuestos_de_la_guardia_rearmable_comparten_un_solo_runner(
    tmp_path: pathlib.Path,
) -> None:
    """La GUI y el agente preguntan a la vez: un solo rearmado, y el runner atestado es el que ejecuta.

    Sin serializar, el segundo rearmado pisa ``_runner`` mientras la aprobación del primero está pendiente:
    el sort aprobado correría sobre un runner cuya atestación nadie aprobó (review CodeRabbit #1204).
    """
    import threading
    import time

    from sky_claw.local.mo2.brokered_loot import VfsRequiredLootRunner

    reconstrucciones: list[Any] = []
    candado = threading.Lock()

    def reconstruir(perfil: str) -> Any:
        time.sleep(0.05)  # el disco tarda: los dos preflights quedan superpuestos
        runner = _runner_con_broker(tmp_path, _Broker())
        with candado:
            reconstrucciones.append(runner)
        return runner

    guardia = VfsRequiredLootRunner("F8 guard: faltaban rutas al arrancar.").rearmable(reconstruir, perfil=PERFIL)

    motivos = await asyncio.gather(
        guardia.motivo_si_el_backend_no_puede_servir(), guardia.motivo_si_el_backend_no_puede_servir()
    )

    assert motivos == [None, None]
    assert len(reconstrucciones) == 1, "dos preflights superpuestos rearmaron dos runners distintos"
    assert guardia._runner is reconstrucciones[0]


#: Runners productivos sobre un backend sano: el operador SÍ tiene que ser preguntado.
RUNNERS_SANOS: dict[str, Callable[[pathlib.Path, _Broker], Any]] = {
    "productivo": _runner_con_broker,
    # La guardia rearmable que encuentra LOOT al preguntar: se rearma una vez y el sort reusa ese runner.
    "guardia_rearmable": _guardia_rearmable_que_rearma_sobre,
}


@pytest.mark.parametrize("runner", sorted(RUNNERS_SANOS))
@pytest.mark.parametrize("superficie", sorted(SUPERFICIES))
async def test_con_el_backend_sano_se_pregunta_una_vez_con_la_atestacion_preparada(
    tmp_path: pathlib.Path, superficie: str, runner: str
) -> None:
    broker = _Broker()
    servicio = await _servicio(tmp_path, RUNNERS_SANOS[runner](tmp_path, broker))
    diario: list[str] = []

    await BACKEND[superficie](servicio, _Guard(diario, Decision.DENIED))

    assert diario == ["aprobar"]
    assert broker.preparaciones == 1
    assert broker.remitidos == 0
