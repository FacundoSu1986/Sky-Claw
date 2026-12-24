"""El agente LLM (Telegram / ``/api/chat``) pregunta el preset de BodySlide igual que la GUI.

Decisión del propietario: las dos superficies se comportan igual. Sin preset, ``run_bodyslide`` no
lanza nada y devuelve la lista verificada del grupo con lo guardado y la sugerencia, para que el
agente le pregunte al operador. Con la barrera baja, un preset explícito no construye (la corrida no
puede honrarlo): el agente guarda la elección con ``save_bodyslide_preset``, como el botón «Guardar
elección» de la GUI. Con la barrera alta, construye con el preset que eligió el operador.
"""

from __future__ import annotations

import json
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.agent.tools.bodyslide_tools import GestorDeTrabajosDeBodySlide
from sky_claw.app.gui.controllers import ritual_runner
from sky_claw.app.orchestrator.tool_strategies.bodyslide import (
    LeerEleccionBodySlideStrategy,
    RunBodySlideStrategy,
)
from sky_claw.local.tools import bodyslide_service
from sky_claw.local.tools.bodyslide_cableado import CableadoDeBodySlide
from sky_claw.local.tools.bodyslide_runner import BodySlideConfig, BodySlideRunner
from sky_claw.local.tools.bodyslide_sugerencia import (
    EleccionDePreset,
    OrigenDeLaSugerencia,
    PresetsNoLegiblesError,
    SugerenciaDePreset,
    eleccion_como_dict,
)

_ELECCION = EleccionDePreset(
    grupo="CBBE",
    verificados=("Curvas", "Zeroed Sliders"),
    guardado="Curvas",
    sugerencia=SugerenciaDePreset(preset="Curvas", origen=OrigenDeLaSugerencia.GUARDADO),
)


class _Avisos:
    async def __call__(self, mensaje: str) -> None:
        return None


def _runner(tmp_path: pathlib.Path) -> Any:
    runner = MagicMock(spec=BodySlideRunner)
    runner.config = BodySlideConfig(bodyslide_exe=tmp_path / "BodySlide.exe", game_path=tmp_path / "game")
    runner.run_batch = AsyncMock()
    return runner


def _registry(tmp_path: pathlib.Path, runner: Any, gestor: GestorDeTrabajosDeBodySlide) -> AsyncToolRegistry:
    mo2 = MagicMock()
    mo2.root = tmp_path
    return AsyncToolRegistry(
        registry=MagicMock(),
        mo2=mo2,
        sync_engine=MagicMock(),
        bodyslide_runner=runner,
        lock_manager=MagicMock(),
        snapshot_manager=MagicMock(),
        bodyslide_jobs=gestor,
    )


@pytest.fixture
def barrera_alta() -> Any:
    with patch.object(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", True):
        yield


# ---------------------------------------------------------------------------
# Sin preset: se pregunta, no se lanza nada
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("barrera", [False, True], ids=["barrera_baja", "barrera_alta"])
async def test_sin_preset_el_agente_pregunta_con_la_lista_verificada_y_no_lanza_nada(
    tmp_path: pathlib.Path, barrera: bool
) -> None:
    # Arrange
    runner = _runner(tmp_path)
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    reg = _registry(tmp_path, runner, gestor)
    with (
        patch.object(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", barrera),
        patch.object(
            bodyslide_service.BodySlidePipelineService, "eleccion_de_preset", AsyncMock(return_value=_ELECCION)
        ) as leer,
    ):
        # Act
        respuesta = json.loads(await reg.execute("run_bodyslide", {"group": "CBBE"}))
    # Assert: no hay trabajo, y la respuesta trae lo que el agente necesita para preguntar.
    leer.assert_awaited_once_with("CBBE")
    assert gestor.actual is None
    runner.run_batch.assert_not_called()
    assert respuesta["success"] is False
    assert respuesta["necesita_preset"] is True
    assert "pregunt" in respuesta["message"].lower()
    assert respuesta["group"] == "CBBE"
    assert respuesta["verificados"] == ["Curvas", "Zeroed Sliders"]
    assert respuesta["guardado"] == "Curvas"
    assert respuesta["sugerencia"] == {"preset": "Curvas", "origen": "guardado"}
    assert respuesta["construccion_habilitada"] is barrera
    # Review CodeRabbit #1131: con la barrera alta, ``resolver_preset`` rechaza un preset distinto del
    # guardado; el paso siguiente manda a guardar primero (como la GUI), con la barrera alta o baja.
    assert "save_bodyslide_preset" in respuesta["message"]


async def test_sin_preset_y_sin_lista_legible_falla_con_el_motivo_sin_inventar_opciones(
    tmp_path: pathlib.Path,
) -> None:
    runner = _runner(tmp_path)
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    reg = _registry(tmp_path, runner, gestor)
    with patch.object(
        bodyslide_service.BodySlidePipelineService,
        "eleccion_de_preset",
        AsyncMock(side_effect=PresetsNoLegiblesError("catálogo ausente")),
    ):
        respuesta = json.loads(await reg.execute("run_bodyslide", {"group": "CBBE"}))
    assert respuesta["success"] is False
    assert "catálogo ausente" in respuesta["message"]
    assert "verificados" not in respuesta
    assert gestor.actual is None


async def test_sin_presets_verificados_el_agente_no_ofrece_elegir(tmp_path: pathlib.Path) -> None:
    vacia = EleccionDePreset(
        grupo="CBBE",
        verificados=(),
        guardado=None,
        sugerencia=SugerenciaDePreset(preset=None, origen=OrigenDeLaSugerencia.NINGUNO),
    )
    runner = _runner(tmp_path)
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    reg = _registry(tmp_path, runner, gestor)
    with patch.object(bodyslide_service.BodySlidePipelineService, "eleccion_de_preset", AsyncMock(return_value=vacia)):
        respuesta = json.loads(await reg.execute("run_bodyslide", {"group": "CBBE"}))
    assert respuesta["success"] is False
    assert respuesta["verificados"] == []
    assert "no hay presets verificados" in respuesta["message"].lower()
    assert gestor.actual is None


# ---------------------------------------------------------------------------
# Con preset: la barrera decide si se construye
# ---------------------------------------------------------------------------


async def test_con_preset_y_la_barrera_baja_no_construye_y_manda_a_guardar(tmp_path: pathlib.Path) -> None:
    runner = _runner(tmp_path)
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    reg = _registry(tmp_path, runner, gestor)
    with (
        patch.object(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", False),
        patch("sky_claw.app.agent.tools.iniciar_run_bodyslide", new=AsyncMock()) as iniciar,
    ):
        respuesta = json.loads(await reg.execute("run_bodyslide", {"group": "CBBE", "preset": "Curvas"}))
    iniciar.assert_not_awaited()
    assert gestor.actual is None
    assert respuesta["success"] is False
    assert "save_bodyslide_preset" in respuesta["message"]


async def test_con_preset_y_la_barrera_alta_construye_con_el_preset_elegido(
    tmp_path: pathlib.Path, barrera_alta: Any
) -> None:
    runner = _runner(tmp_path)
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    reg = _registry(tmp_path, runner, gestor)
    with patch("sky_claw.app.agent.tools.iniciar_run_bodyslide", new=AsyncMock(return_value="{}")) as iniciar:
        await reg.execute("run_bodyslide", {"group": "CBBE", "preset": "Curvas", "build_morphs": False})
    iniciar.assert_awaited_once()
    assert iniciar.await_args.kwargs["group"] == "CBBE"
    assert iniciar.await_args.kwargs["preset"] == "Curvas"
    assert iniciar.await_args.kwargs["build_morphs"] is False


async def test_sin_runner_responde_no_configurado_antes_de_preguntar(tmp_path: pathlib.Path) -> None:
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    reg = _registry(tmp_path, None, gestor)
    respuesta = json.loads(await reg.execute("run_bodyslide", {"group": "CBBE"}))
    assert "not configured" in respuesta["error"]
    assert gestor.actual is None


# ---------------------------------------------------------------------------
# Hermanos: GUI y agente leen lo mismo, del mismo lugar
# ---------------------------------------------------------------------------


def test_las_dos_superficies_leen_la_misma_barrera() -> None:
    with patch.object(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", True):
        assert bodyslide_service.construccion_con_preset_habilitada() is True
        assert ritual_runner.construccion_bodyslide_habilitada() is True
    with patch.object(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", False):
        assert bodyslide_service.construccion_con_preset_habilitada() is False
        assert ritual_runner.construccion_bodyslide_habilitada() is False


async def test_la_gui_y_el_agente_describen_la_eleccion_con_la_misma_forma(tmp_path: pathlib.Path) -> None:
    # Arrange: la misma elección detrás de las dos superficies.
    cableado = CableadoDeBodySlide(
        runner=lambda: _runner(tmp_path), destino=lambda: None, presets=lambda: {}, config_path=None
    )
    gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
    reg = _registry(tmp_path, _runner(tmp_path), gestor)
    with patch.object(
        bodyslide_service.BodySlidePipelineService, "eleccion_de_preset", AsyncMock(return_value=_ELECCION)
    ):
        # Act
        de_la_gui = await LeerEleccionBodySlideStrategy(
            cableado=cableado, lock_manager=None, snapshot_manager=None
        ).execute({"group": "CBBE"})
        del_agente = json.loads(await reg.execute("run_bodyslide", {"group": "CBBE"}))
    # Assert
    forma = eleccion_como_dict(_ELECCION)
    assert {clave: de_la_gui[clave] for clave in forma} == forma
    assert {clave: del_agente[clave] for clave in forma} == forma


@pytest.mark.parametrize("superficie", ["gui", "agente"])
async def test_ninguna_superficie_construye_sin_un_preset_explicito(
    tmp_path: pathlib.Path, superficie: str, barrera_alta: Any
) -> None:
    """Enumera las dos superficies que llegan a la construcción: ninguna corre con el preset implícito."""
    runner = _runner(tmp_path)
    if superficie == "gui":
        cableado = CableadoDeBodySlide(
            runner=lambda: runner, destino=lambda: None, presets=lambda: {}, config_path=None
        )
        estrategia = RunBodySlideStrategy(cableado=cableado, lock_manager=None, snapshot_manager=None)
        with pytest.raises(ValueError, match="preset"):
            estrategia.validate_for_approval({"group": "CBBE"})
        respuesta = await estrategia.execute({"group": "CBBE"})
        assert respuesta["success"] is False
    else:
        gestor = GestorDeTrabajosDeBodySlide(notificar=_Avisos())
        reg = _registry(tmp_path, runner, gestor)
        with patch.object(
            bodyslide_service.BodySlidePipelineService, "eleccion_de_preset", AsyncMock(return_value=_ELECCION)
        ):
            respuesta = json.loads(await reg.execute("run_bodyslide", {"group": "CBBE"}))
        assert respuesta["success"] is False
        assert gestor.actual is None
    runner.run_batch.assert_not_called()
