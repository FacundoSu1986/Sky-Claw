"""El agente LLM pide la aprobación del operador antes de correr LOOT, Pandora y BodySlide.

Propiedad: *una corrida que el agente lanza sobre el juego solo arranca con ``APPROVED``*. Sin guard,
rechazada, vencida o con el canal caído, no corre nada (fail-closed). El pedido va después de las
precondiciones de la tool y antes de tomar el lock.

Ancla que enumera, no que muestrea: ``HERRAMIENTAS_CON_APROBACION_DE_CORRIDA`` se congela por igualdad
literal y cada tool del conjunto tiene su receta; sumar una tool sin receta rompe el test, y la receta
la mete en todos los casos de comportamiento.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import pathlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.agent.router import DEFAULT_TOOL_ROUND_TIMEOUT
from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.agent.tools.aprobacion_corridas import (
    HERRAMIENTAS_CON_APROBACION_DE_CORRIDA,
    PLAZO_APROBACION_EN_ROUND_S,
)
from sky_claw.app.agent.tools.bodyslide_tools import GestorDeTrabajosDeBodySlide
from sky_claw.app.security.hitl import Decision, HITLGuard
from sky_claw.local.tools.bodyslide_runner import BodySlideConfig, BodySlideRunner


class _Guard:
    """Doble del ``HITLGuard``: anota cada pedido y contesta con la decisión fija (o lanza)."""

    def __init__(self, decision: Decision | None = None, *, error: Exception | None = None) -> None:
        self.decision = decision
        self.error = error
        self.pedidos: list[dict[str, Any]] = []

    async def request_approval(self, **kwargs: Any) -> Decision:
        self.pedidos.append(kwargs)
        if self.error is not None:
            raise self.error
        assert self.decision is not None
        return self.decision


class _Avisos:
    async def __call__(self, mensaje: str) -> None:
        return None


@dataclass
class _Corrida:
    """Lo que una receta devuelve: el resultado que ve el agente y si la corrida llegó a lanzarse."""

    resultado: dict[str, Any]
    corrio: bool


Receta = Callable[[pathlib.Path, Any, bool], Awaitable[_Corrida]]


def _registry(tmp_path: pathlib.Path, hitl: Any, **kwargs: Any) -> AsyncToolRegistry:
    mo2 = MagicMock()
    mo2.root = tmp_path
    mo2.data_root = tmp_path
    return AsyncToolRegistry(
        registry=MagicMock(),
        mo2=mo2,
        sync_engine=MagicMock(),
        loot_exe=None,
        hitl=hitl,
        lock_manager=MagicMock(),
        **kwargs,
    )


async def _receta_loot(tmp_path: pathlib.Path, hitl: Any, precondiciones: bool) -> _Corrida:
    servicio = MagicMock()
    servicio.return_value.sort_load_order = AsyncMock(return_value={"success": True, "message": ""})
    reg = _registry(
        tmp_path,
        hitl,
        loot_runner=MagicMock(),
        # Sin snapshots, LOOT falla cerrado ANTES de pedir aprobación.
        snapshot_manager=MagicMock() if precondiciones else None,
    )
    with patch("sky_claw.local.tools.loot_service.LootSortingService", servicio):
        resultado = json.loads(await reg.execute("run_loot_sort", {}))
    return _Corrida(resultado, servicio.called)


async def _receta_pandora(tmp_path: pathlib.Path, hitl: Any, precondiciones: bool) -> _Corrida:
    servicio = MagicMock()
    servicio.return_value.generate_animations = AsyncMock(return_value={"success": True, "message": ""})
    reg = _registry(
        tmp_path,
        hitl,
        # Sin runner, Pandora responde "not configured" ANTES de pedir aprobación.
        pandora_runner=MagicMock() if precondiciones else None,
        snapshot_manager=MagicMock(),
    )
    with (
        patch.object(AsyncToolRegistry, "_resolve_pandora_runner", lambda self: self._pandora_runner),
        patch("sky_claw.local.tools.pandora_service.PandoraPipelineService", servicio),
    ):
        resultado = json.loads(await reg.execute("run_pandora", {}))
    return _Corrida(resultado, servicio.called)


async def _receta_bodyslide(tmp_path: pathlib.Path, hitl: Any, precondiciones: bool) -> _Corrida:
    runner = MagicMock(spec=BodySlideRunner)
    runner.config = BodySlideConfig(bodyslide_exe=tmp_path / "BodySlide.exe", game_path=tmp_path / "game")
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    corrida = AsyncMock(return_value=json.dumps({"success": True, "message": ""}))
    reg = _registry(
        tmp_path,
        hitl,
        bodyslide_runner=runner,
        snapshot_manager=MagicMock(),
        # Sin gestor, run_bodyslide falla cerrado ANTES de lanzar el trabajo (y de pedir aprobación).
        bodyslide_jobs=gestor if precondiciones else None,
    )
    # El gate que pregunta el preset (test_bodyslide_agente_pide_preset) se deja pasar: acá se prueba
    # la aprobación de la corrida, no la elección del preset.
    with (
        patch("sky_claw.app.agent.tools.respuesta_sin_construir_bodyslide", new=AsyncMock(return_value=None)),
        patch("sky_claw.app.agent.tools.bodyslide_tools.run_bodyslide_batch", corrida),
    ):
        respuesta = json.loads(await reg.execute("run_bodyslide", {"group": "CBBE", "preset": "Curvas"}))
        trabajo = gestor.actual
        if trabajo is None:
            return _Corrida(respuesta, corrida.called)
        assert trabajo.tarea is not None
        await asyncio.wait_for(trabajo.tarea, timeout=5)
    # La tool respondió enseguida con el trabajo; lo que decidió el operador es el resultado del trabajo.
    assert respuesta["success"] is True
    return _Corrida(trabajo.resultado or {}, corrida.called)


RECETAS: dict[str, Receta] = {
    "run_loot_sort": _receta_loot,
    "run_pandora": _receta_pandora,
    "run_bodyslide": _receta_bodyslide,
}

#: Plazo que cada tool pasa al guard: las que corren dentro del round vencen antes que él.
PLAZOS_ESPERADOS: dict[str, float | None] = {
    "run_loot_sort": PLAZO_APROBACION_EN_ROUND_S,
    "run_pandora": PLAZO_APROBACION_EN_ROUND_S,
    "run_bodyslide": None,
}

HERRAMIENTAS = sorted(HERRAMIENTAS_CON_APROBACION_DE_CORRIDA)


# ---------------------------------------------------------------------------
# Anclas
# ---------------------------------------------------------------------------


def test_el_conjunto_de_tools_con_aprobacion_esta_congelado() -> None:
    assert frozenset({"run_loot_sort", "run_pandora", "run_bodyslide"}) == HERRAMIENTAS_CON_APROBACION_DE_CORRIDA


def test_cada_tool_con_aprobacion_tiene_su_receta() -> None:
    assert set(RECETAS) == set(HERRAMIENTAS_CON_APROBACION_DE_CORRIDA)
    assert set(PLAZOS_ESPERADOS) == set(HERRAMIENTAS_CON_APROBACION_DE_CORRIDA)


def test_las_tools_con_aprobacion_estan_registradas() -> None:
    reg = _registry(pathlib.Path("."), None)
    assert set(reg.tools) >= HERRAMIENTAS_CON_APROBACION_DE_CORRIDA


def test_el_plazo_en_el_round_vence_antes_que_el_round_y_deja_margen_a_la_corrida() -> None:
    assert PLAZO_APROBACION_EN_ROUND_S > 0
    assert PLAZO_APROBACION_EN_ROUND_S + 30 <= DEFAULT_TOOL_ROUND_TIMEOUT


# ---------------------------------------------------------------------------
# Comportamiento, para cada tool del conjunto
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
async def test_sin_guard_no_corre(tmp_path: pathlib.Path, herramienta: str) -> None:
    corrida = await RECETAS[herramienta](tmp_path, None, True)

    assert corrida.corrio is False
    assert corrida.resultado["success"] is False
    assert corrida.resultado["status"] == "denied"
    assert "aprobación" in corrida.resultado["message"]


@pytest.mark.parametrize("decision", [Decision.DENIED, Decision.TIMEOUT], ids=["rechazada", "vencida"])
@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
async def test_sin_aprobacion_no_corre(tmp_path: pathlib.Path, herramienta: str, decision: Decision) -> None:
    guard = _Guard(decision)

    corrida = await RECETAS[herramienta](tmp_path, guard, True)

    assert corrida.corrio is False
    assert corrida.resultado["success"] is False
    assert corrida.resultado["status"] == "denied"
    assert len(guard.pedidos) == 1
    if decision is Decision.TIMEOUT:
        assert "a tiempo" in corrida.resultado["message"]


@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
async def test_con_aprobacion_corre_y_el_pedido_es_legible(tmp_path: pathlib.Path, herramienta: str) -> None:
    guard = _Guard(Decision.APPROVED)

    corrida = await RECETAS[herramienta](tmp_path, guard, True)

    assert corrida.corrio is True
    assert corrida.resultado["success"] is True
    [pedido] = guard.pedidos
    # Misma categoría que la instalación de mods: modal en la GUI, Telegram sin GUI.
    assert pedido["category"] == "tool_execution"
    assert pedido["request_id"].startswith("agente-corrida-")
    assert herramienta.split("_")[1] in pedido["reason"].lower()
    assert pedido["reason"].strip()
    assert pedido["detail"].strip()
    assert pedido["timeout"] == PLAZOS_ESPERADOS[herramienta]


@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
async def test_un_canal_de_aprobacion_que_falla_no_deja_correr(tmp_path: pathlib.Path, herramienta: str) -> None:
    guard = _Guard(error=RuntimeError("canal caído"))

    corrida = await RECETAS[herramienta](tmp_path, guard, True)

    assert corrida.corrio is False
    assert corrida.resultado["success"] is False
    assert corrida.resultado["status"] == "denied"


@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
async def test_sin_precondiciones_no_se_le_pregunta_al_operador(tmp_path: pathlib.Path, herramienta: str) -> None:
    guard = _Guard(Decision.APPROVED)

    corrida = await RECETAS[herramienta](tmp_path, guard, False)

    assert corrida.corrio is False
    assert corrida.resultado["success"] is False
    assert guard.pedidos == []


@pytest.mark.parametrize("herramienta", HERRAMIENTAS)
async def test_con_el_hitl_guard_real_la_decision_del_operador_manda(tmp_path: pathlib.Path, herramienta: str) -> None:
    """El contrato del doble coincide con el del guard real (incluido el plazo por solicitud)."""
    pedidos: list[Any] = []
    guard: HITLGuard

    async def _notificar(req: Any) -> None:
        pedidos.append(req)
        asyncio.get_running_loop().call_soon(lambda: asyncio.ensure_future(guard.respond(req.request_id, False)))

    guard = HITLGuard(notify_fn=_notificar, timeout=5)

    corrida = await RECETAS[herramienta](tmp_path, guard, True)

    assert corrida.corrio is False
    assert corrida.resultado["status"] == "denied"
    assert [p.category for p in pedidos] == ["tool_execution"]


class _GuardQueEspera:
    """Doble del ``HITLGuard`` que deja el pedido abierto: el operador todavía no contestó."""

    def __init__(self) -> None:
        self.pedido = asyncio.Event()

    async def request_approval(self, **_kwargs: Any) -> Decision:
        self.pedido.set()
        await asyncio.Event().wait()  # nunca contesta: solo sale por cancelación
        raise AssertionError("inalcanzable")


@pytest.mark.parametrize("herramienta", ["run_loot_sort", "run_pandora"])
async def test_cancelar_con_la_aprobacion_pendiente_propaga_y_no_corre(
    tmp_path: pathlib.Path, herramienta: str
) -> None:
    """Una cancelación (el round del router, el apagado) mientras se espera al operador sale como
    cancelación: no se convierte en un rechazo legible ni deja correr la herramienta."""
    guard = _GuardQueEspera()
    servicio = MagicMock()
    servicio.return_value.sort_load_order = AsyncMock(return_value={"success": True, "message": ""})
    servicio.return_value.generate_animations = AsyncMock(return_value={"success": True, "message": ""})
    reg = _registry(tmp_path, guard, loot_runner=MagicMock(), pandora_runner=MagicMock(), snapshot_manager=MagicMock())
    with (
        patch.object(AsyncToolRegistry, "_resolve_pandora_runner", lambda self: self._pandora_runner),
        patch("sky_claw.local.tools.loot_service.LootSortingService", servicio),
        patch("sky_claw.local.tools.pandora_service.PandoraPipelineService", servicio),
    ):
        tarea = asyncio.create_task(reg.execute(herramienta, {}))
        await asyncio.wait_for(guard.pedido.wait(), timeout=5)
        tarea.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tarea

    assert servicio.called is False


async def test_cancelar_bodyslide_con_la_aprobacion_pendiente_cierra_el_trabajo_cancelado(
    tmp_path: pathlib.Path,
) -> None:
    guard = _GuardQueEspera()
    runner = MagicMock(spec=BodySlideRunner)
    runner.config = BodySlideConfig(bodyslide_exe=tmp_path / "BodySlide.exe", game_path=tmp_path / "game")
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    corrida = AsyncMock(return_value=json.dumps({"success": True, "message": ""}))
    reg = _registry(tmp_path, guard, bodyslide_runner=runner, snapshot_manager=MagicMock(), bodyslide_jobs=gestor)
    with (
        patch("sky_claw.app.agent.tools.respuesta_sin_construir_bodyslide", new=AsyncMock(return_value=None)),
        patch("sky_claw.app.agent.tools.bodyslide_tools.run_bodyslide_batch", corrida),
    ):
        respuesta = json.loads(await reg.execute("run_bodyslide", {"group": "CBBE", "preset": "Curvas"}))
        trabajo = gestor.actual
        assert respuesta["success"] is True
        assert trabajo is not None and trabajo.tarea is not None
        await asyncio.wait_for(guard.pedido.wait(), timeout=5)
        trabajo.tarea.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(trabajo.tarea, timeout=5)

    assert trabajo.estado == "cancelado"
    assert corrida.called is False
