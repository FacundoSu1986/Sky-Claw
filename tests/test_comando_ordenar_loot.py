"""Una sola definición del comando «ordenar con LOOT» para la GUI y el agente LLM.

Propiedad del mecanismo: *lo que el operador aprueba es lo que se ejecuta solo si las DOS
superficies capturan la atestación VFS antes de la espera humana, la limpian siempre y le muestran
el mismo texto*. La GUI lo hacía (``HitlGateMiddleware`` → ``prepare_for_approval``); el agente
pedía aprobación sin capturarla, así que el fingerprint se tomaba después de la espera.

Las recetas enumeran las dos superficies (``SUPERFICIES`` congelado por igualdad): una superficie
nueva sin receta rompe el ancla.
"""

from __future__ import annotations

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


# --- H-6 (resto): broker en cuarentena o sin bridge de MO2 ---------------------------------------------
#
# Propiedad: *al operador no se le pregunta por una corrida que el broker va a rechazar*. El broker rechaza
# en ``submit`` por dos motivos que se conocen ANTES de preguntar: la instancia en cuarentena y el bridge
# de MO2 sin conectar (MO2 cerrado o bundle viejo). Es la misma pregunta que DynDOLOD se hace en
# ``preflight_backend``. Se enumeran los dos motivos por las dos superficies.


class _BrokerQueNoSirve:
    """Doble del ``VfsExecutionBroker``: sólo los dos atributos que se consultan antes de preguntar."""

    def __init__(self, *, cuarentena: str | None, bridge_conectado: bool) -> None:
        self.quarantine_reason = cuarentena
        self._bridge_conectado = bridge_conectado
        self.remitidos = 0

    async def wait_until_ready(self) -> None:
        from sky_claw.local.mo2.vfs_broker import VfsBrokerError

        if not self._bridge_conectado:
            raise VfsBrokerError("MO2 bridge no se conectó al broker: abrí MO2")

    async def submit(self, *args: Any, **kwargs: Any) -> Any:
        self.remitidos += 1
        raise AssertionError("no se tendría que remitir un job")


BACKENDS_QUE_NO_SIRVEN: dict[str, tuple[_BrokerQueNoSirve, str]] = {
    "cuarentena": (_BrokerQueNoSirve(cuarentena="lock huérfano", bridge_conectado=True), "cuarentena"),
    "sin_bridge": (_BrokerQueNoSirve(cuarentena=None, bridge_conectado=False), "abrí MO2"),
}


async def _servicio_con_broker(tmp_path: pathlib.Path, broker: _BrokerQueNoSirve) -> Any:
    """Servicio real con el runner productivo (``BrokeredLootRunner``) sobre un broker que no puede servir."""
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.local.mo2.brokered_loot import BrokeredLootRunner
    from sky_claw.local.tools.loot_service import LootSortingService

    class _Runner(BrokeredLootRunner):
        # La atestación no es lo que se prueba acá: se captura sin leer un MO2 real.
        async def prepare_attestation(self) -> Any:
            return None

    (tmp_path / "game").mkdir()
    loot = tmp_path / "LOOT" / "LOOT.exe"
    loot.parent.mkdir()
    loot.write_bytes(b"")
    runner = _Runner(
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
    snapshots = FileSnapshotManager(snapshot_dir=tmp_path / "snapshots")
    await snapshots.initialize()
    return LootSortingService(snapshot_manager=snapshots, loot_runner=runner, require_vfs=True)


async def _broker_gui(tmp_path: pathlib.Path, guard: _Guard, broker: _BrokerQueNoSirve) -> dict[str, Any]:
    servicio = await _servicio_con_broker(tmp_path, broker)
    estrategia = ExecuteLootSortingStrategy(servicio, lambda: PERFIL)
    from sky_claw.app.orchestrator.tool_strategies.middleware import ErrorWrappingMiddleware

    async def siguiente() -> dict[str, Any]:
        return await estrategia.execute({})

    async def con_gate() -> dict[str, Any]:
        return await HitlGateMiddleware(guard)(estrategia, {}, siguiente)  # type: ignore[arg-type]

    resultado: dict[str, Any] = await ErrorWrappingMiddleware("LootExecutionFailed")(estrategia, {}, con_gate)  # type: ignore[arg-type]
    return resultado


async def _broker_agente(tmp_path: pathlib.Path, guard: _Guard, broker: _BrokerQueNoSirve) -> dict[str, Any]:
    mo2 = MagicMock()
    mo2.root = tmp_path
    mo2.data_root = tmp_path
    reg = AsyncToolRegistry(
        registry=MagicMock(),
        mo2=mo2,
        sync_engine=MagicMock(),
        hitl=guard,
        lock_manager=MagicMock(),
        loot_service=await _servicio_con_broker(tmp_path, broker),
        mo2_profile=PERFIL,
    )
    resultado: dict[str, Any] = json.loads(await reg.execute(ordenar_loot.NOMBRE_AGENTE, {}))
    return resultado


CON_BROKER: dict[str, Callable[[pathlib.Path, _Guard, _BrokerQueNoSirve], Awaitable[dict[str, Any]]]] = {
    "gui": _broker_gui,
    "agente": _broker_agente,
}


def test_las_recetas_con_broker_cubren_las_mismas_superficies() -> None:
    assert set(CON_BROKER) == SUPERFICIES


@pytest.mark.parametrize("motivo", sorted(BACKENDS_QUE_NO_SIRVEN))
@pytest.mark.parametrize("superficie", sorted(SUPERFICIES))
async def test_si_el_broker_no_puede_servir_no_se_le_pregunta_al_operador(
    tmp_path: pathlib.Path, superficie: str, motivo: str
) -> None:
    plantilla, esperado = BACKENDS_QUE_NO_SIRVEN[motivo]
    broker = _BrokerQueNoSirve(cuarentena=plantilla.quarantine_reason, bridge_conectado=plantilla._bridge_conectado)
    diario: list[str] = []
    guard = _Guard(diario, Decision.APPROVED)

    resultado = await CON_BROKER[superficie](tmp_path, guard, broker)

    assert diario == [], "se le preguntó al operador por una corrida que el broker va a rechazar"
    assert broker.remitidos == 0
    assert resultado.get("success") is not True
    assert esperado in json.dumps(resultado, ensure_ascii=False), "el operador tiene que leer por qué no corre"
