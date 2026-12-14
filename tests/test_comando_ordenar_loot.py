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
