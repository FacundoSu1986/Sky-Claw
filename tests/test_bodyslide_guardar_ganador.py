"""BodySlide PR 4c-2 (D-N7) — guardar el ganador de un choque de salida.

El veredicto ``CONFLICT_IN_GROUP`` nombra la clave y sus candidatos; el operador elige
uno y esa elección se guarda por ``(grupo, clave)`` con la misma receta que los presets:
una sola función relee el disco bajo el lock de escritura y cambia una entrada. Las dos
superficies (tool del agente y strategy de la GUI) guardan por esa MISMA función; este
archivo las enumera a las dos.

D-N7 exige validar contra la copia vigente ANTES de pedir aprobación: la clave tiene que
chocar en ese grupo y el outfit ser candidato de ese choque. Los tests usan un catálogo
sintético (una salida en conflicto con dos candidatos); ningún test toca MO2 real.
"""

from __future__ import annotations

import contextlib
import json
import pathlib
from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.security.hitl import Decision
from sky_claw.local.tools.bodyslide_catalogo import CatalogoError, ConflictoDeClave, SalidasDeGrupo
from sky_claw.local.tools.bodyslide_headless import HeadlessContractError
from sky_claw.local.tools.bodyslide_presets import leer_ganadores
from sky_claw.local.tools.bodyslide_seleccion import validar_candidato_de_choque

_CLAVE = "meshes\\actors\\character\\character assets\\femalebody_0"
_OTRO_CLAVE = "meshes\\armor\\cbbe\\body"
_CANDIDATOS = ("CBBE Body", "Otro Body")


def _conflicto(clave: str = _CLAVE, candidatos: tuple[str, ...] = _CANDIDATOS) -> ConflictoDeClave:
    return ConflictoDeClave(grafias=(clave,), outfits=candidatos)


def _salidas(*conflictos: ConflictoDeClave) -> SalidasDeGrupo:
    return SalidasDeGrupo(
        grupo="CBBE",
        outfits=("CBBE Body", "Otro Body"),
        nif=(),
        conflictos=(),
        conflictos_de_clave=tuple(conflictos),
    )


@contextlib.contextmanager
def _catalogo(*conflictos: ConflictoDeClave) -> Iterator[None]:
    """La copia vigente contiene exactamente estos choques, en ambas superficies."""
    salidas = _salidas(*conflictos)
    with (
        patch("sky_claw.local.tools.bodyslide_service.salidas_vigentes_de_grupo", return_value=salidas),
    ):
        yield


def _destino() -> Any:
    return "destino-falso de tests"


@pytest.fixture
def config_path(tmp_path: pathlib.Path) -> pathlib.Path:
    ruta = tmp_path / "config.toml"
    ruta.write_text('mo2_root = "D:/Modding/MO2"\n', encoding="utf-8")
    return ruta


def _hitl(decision: Decision) -> MagicMock:
    hitl = MagicMock()
    hitl.request_approval = AsyncMock(return_value=decision)
    return hitl


# ---------------------------------------------------------------------------
# Validador puro: la clave choca y el outfit es candidato
# ---------------------------------------------------------------------------


def test_un_candidato_del_choque_pasa() -> None:
    validar_candidato_de_choque((_conflicto(),), _CLAVE, "CBBE Body")
    validar_candidato_de_choque((_conflicto(),), _CLAVE.upper(), "Otro Body")


def test_una_clave_que_no_choca_se_rechaza() -> None:
    with pytest.raises(HeadlessContractError):
        validar_candidato_de_choque((_conflicto(),), "meshes\\nadie", "CBBE Body")
    with pytest.raises(HeadlessContractError):
        validar_candidato_de_choque((), _CLAVE, "CBBE Body")


def test_un_outfit_que_no_es_candidato_se_rechaza() -> None:
    with pytest.raises(HeadlessContractError):
        validar_candidato_de_choque((_conflicto(),), _CLAVE, "Tercero")


# ---------------------------------------------------------------------------
# Tool del agente: guardar exige la aprobación del operador sobre el triple
# ---------------------------------------------------------------------------


async def test_con_aprobacion_guarda_el_triple_exacto_que_se_mostro(config_path: pathlib.Path) -> None:
    from sky_claw.app.agent.tools.bodyslide_tools import guardar_ganador_bodyslide

    hitl = _hitl(Decision.APPROVED)
    with _catalogo(_conflicto()):
        respuesta = json.loads(
            await guardar_ganador_bodyslide(
                hitl, config_path, group="CBBE", key=_CLAVE, outfit="CBBE Body", destino=_destino
            )
        )
    assert respuesta["success"] is True
    assert respuesta["message"] == ""
    assert leer_ganadores(config_path) == {"CBBE": {_CLAVE: "CBBE Body"}}
    hitl.request_approval.assert_awaited_once()
    kwargs = hitl.request_approval.await_args.kwargs
    assert "'CBBE'" in kwargs["reason"]
    assert repr(_CLAVE) in kwargs["reason"]
    assert "CBBE Body" in kwargs["reason"]
    assert kwargs["category"] == "tool_execution"


@pytest.mark.parametrize("decision", [Decision.DENIED, Decision.TIMEOUT])
async def test_sin_aprobacion_no_escribe_nada(config_path: pathlib.Path, decision: Decision) -> None:
    from sky_claw.app.agent.tools.bodyslide_tools import guardar_ganador_bodyslide

    antes = config_path.read_bytes()
    with _catalogo(_conflicto()):
        respuesta = json.loads(
            await guardar_ganador_bodyslide(
                _hitl(decision), config_path, group="CBBE", key=_CLAVE, outfit="CBBE Body", destino=_destino
            )
        )
    assert respuesta["success"] is False
    assert decision.value in respuesta["message"]
    assert config_path.read_bytes() == antes


async def test_sin_canal_de_aprobacion_no_escribe_nada(config_path: pathlib.Path) -> None:
    from sky_claw.app.agent.tools.bodyslide_tools import guardar_ganador_bodyslide

    antes = config_path.read_bytes()
    with _catalogo(_conflicto()):
        respuesta = json.loads(
            await guardar_ganador_bodyslide(
                None, config_path, group="CBBE", key=_CLAVE, outfit="CBBE Body", destino=_destino
            )
        )
    assert respuesta["success"] is False
    assert respuesta["message"]
    assert config_path.read_bytes() == antes


async def test_sin_ruta_de_config_no_pide_aprobacion() -> None:
    from sky_claw.app.agent.tools.bodyslide_tools import guardar_ganador_bodyslide

    hitl = _hitl(Decision.APPROVED)
    respuesta = json.loads(
        await guardar_ganador_bodyslide(hitl, None, group="CBBE", key=_CLAVE, outfit="CBBE Body", destino=_destino)
    )
    assert respuesta["success"] is False
    hitl.request_approval.assert_not_awaited()


@pytest.mark.parametrize(
    "grupo,clave,outfit", [("", _CLAVE, "CBBE Body"), ("CBBE", "", "CBBE Body"), ("CBBE", _CLAVE, "")]
)
async def test_un_triple_invalido_no_llega_a_pedir_aprobacion(
    config_path: pathlib.Path, grupo: str, clave: str, outfit: str
) -> None:
    from sky_claw.app.agent.tools.bodyslide_tools import guardar_ganador_bodyslide

    hitl = _hitl(Decision.APPROVED)
    antes = config_path.read_bytes()
    respuesta = json.loads(
        await guardar_ganador_bodyslide(hitl, config_path, group=grupo, key=clave, outfit=outfit, destino=_destino)
    )
    assert respuesta["success"] is False
    hitl.request_approval.assert_not_awaited()
    assert config_path.read_bytes() == antes


@pytest.mark.parametrize("grupo", ["CBBE ", "CON", "CBBE."])
async def test_un_grupo_fuera_del_contrato_del_runner_no_se_guarda(config_path: pathlib.Path, grupo: str) -> None:
    """El grupo pasa el patrón del schema pero el runner nunca lo aceptaría: no se guarda ni se pregunta."""
    from sky_claw.app.agent.tools.bodyslide_tools import guardar_ganador_bodyslide

    hitl = _hitl(Decision.APPROVED)
    antes = config_path.read_bytes()
    respuesta = json.loads(
        await guardar_ganador_bodyslide(
            hitl, config_path, group=grupo, key=_CLAVE, outfit="CBBE Body", destino=_destino
        )
    )
    assert respuesta["success"] is False
    hitl.request_approval.assert_not_awaited()
    assert config_path.read_bytes() == antes
    assert leer_ganadores(config_path) == {}


@pytest.mark.parametrize(
    "clave,outfit",
    [
        ("meshes\\nadie", "CBBE Body"),
        (_CLAVE, "Tercero"),
        (_OTRO_CLAVE, "CBBE Body"),
    ],
)
async def test_una_eleccion_fuera_del_choque_no_se_guarda_ni_se_pregunta(
    config_path: pathlib.Path, clave: str, outfit: str
) -> None:
    """D-N7: clave que no choca u outfit que no es candidato se rechazan antes del HITL."""
    from sky_claw.app.agent.tools.bodyslide_tools import guardar_ganador_bodyslide

    hitl = _hitl(Decision.APPROVED)
    antes = config_path.read_bytes()
    with _catalogo(_conflicto()):
        respuesta = json.loads(
            await guardar_ganador_bodyslide(hitl, config_path, group="CBBE", key=clave, outfit=outfit, destino=_destino)
        )
    assert respuesta["success"] is False
    hitl.request_approval.assert_not_awaited()
    assert config_path.read_bytes() == antes
    assert leer_ganadores(config_path) == {}


async def test_sin_destino_no_se_puede_validar_y_no_se_pregunta(config_path: pathlib.Path) -> None:
    from sky_claw.app.agent.tools.bodyslide_tools import guardar_ganador_bodyslide

    hitl = _hitl(Decision.APPROVED)
    antes = config_path.read_bytes()
    respuesta = json.loads(
        await guardar_ganador_bodyslide(hitl, config_path, group="CBBE", key=_CLAVE, outfit="CBBE Body", destino=None)
    )
    assert respuesta["success"] is False
    hitl.request_approval.assert_not_awaited()
    assert config_path.read_bytes() == antes


async def test_catalogo_ilegible_no_escribe_ni_pregunta(config_path: pathlib.Path) -> None:
    from sky_claw.app.agent.tools.bodyslide_tools import guardar_ganador_bodyslide

    hitl = _hitl(Decision.APPROVED)
    antes = config_path.read_bytes()
    with patch(
        "sky_claw.local.tools.bodyslide_service.salidas_vigentes_de_grupo",
        side_effect=CatalogoError("GRUPO_INEXISTENTE", "grupo ilegible en este test"),
    ):
        respuesta = json.loads(
            await guardar_ganador_bodyslide(
                hitl, config_path, group="CBBE", key=_CLAVE, outfit="CBBE Body", destino=_destino
            )
        )
    assert respuesta["success"] is False
    hitl.request_approval.assert_not_awaited()
    assert config_path.read_bytes() == antes


@pytest.mark.parametrize(
    "clave,outfit",
    [(_CLAVE, "O" * 129), ("meshes\\" + "k" * 600, "CBBE Body")],
    ids=["outfit-largo", "clave-larga"],
)
async def test_lo_que_el_catalogo_declara_entra_por_el_schema(
    config_path: pathlib.Path, clave: str, outfit: str
) -> None:
    """Regresión: el largo de clave y outfit no lo decide el schema sino el catálogo."""
    from sky_claw.app.agent.tools import AsyncToolRegistry

    reg = AsyncToolRegistry(
        registry=MagicMock(),
        mo2=MagicMock(),
        sync_engine=MagicMock(),
        loot_exe=None,
        hitl=_hitl(Decision.APPROVED),
        config_path=config_path,
    )
    with _catalogo(_conflicto(clave=clave, candidatos=(outfit, "Otro Body"))):
        respuesta = json.loads(
            await reg.execute("save_bodyslide_winner", {"group": "CBBE", "key": clave, "outfit": outfit})
        )
    assert respuesta["success"] is True
    assert leer_ganadores(config_path) == {"CBBE": {clave: outfit}}


def test_el_registry_expone_la_tool_de_ganador_con_su_schema() -> None:
    from sky_claw.app.agent.tools import AsyncToolRegistry

    reg = AsyncToolRegistry(registry=MagicMock(), mo2=MagicMock(), sync_engine=MagicMock(), loot_exe=None)
    herramienta = reg.tools["save_bodyslide_winner"]
    assert set(herramienta.input_schema["properties"]) == {"group", "key", "outfit"}
    assert "operator" in herramienta.description


async def test_el_registry_guarda_con_su_hitl_y_su_ruta(tmp_path: pathlib.Path) -> None:
    from sky_claw.app.agent.tools import AsyncToolRegistry

    ruta = tmp_path / "config.toml"
    ruta.write_text('mo2_root = "D:/Modding/MO2"\n', encoding="utf-8")
    hitl = _hitl(Decision.APPROVED)
    reg = AsyncToolRegistry(
        registry=MagicMock(), mo2=MagicMock(), sync_engine=MagicMock(), loot_exe=None, hitl=hitl, config_path=ruta
    )
    with _catalogo(_conflicto()):
        respuesta = json.loads(
            await reg.execute("save_bodyslide_winner", {"group": "CBBE", "key": _CLAVE, "outfit": "CBBE Body"})
        )
    assert respuesta["success"] is True
    assert leer_ganadores(ruta) == {"CBBE": {_CLAVE: "CBBE Body"}}


# ---------------------------------------------------------------------------
# Strategy de la GUI: el clic del operador es la confirmación (igual que preset)
# ---------------------------------------------------------------------------


def _cableado_con_ruta(ruta: pathlib.Path):
    from sky_claw.local.tools.bodyslide_cableado import CableadoDeBodySlide

    return CableadoDeBodySlide(
        runner=lambda: None, destino=lambda: "destino-falso de tests", presets=None, config_path=ruta, ganadores=None
    )


async def test_la_gui_guarda_el_triple_por_la_misma_funcion(config_path: pathlib.Path) -> None:
    from sky_claw.app.orchestrator.tool_strategies.bodyslide import GuardarGanadorBodySlideStrategy

    with _catalogo(_conflicto()):
        respuesta = await GuardarGanadorBodySlideStrategy(cableado=_cableado_con_ruta(config_path)).execute(
            {"group": "CBBE", "key": _CLAVE, "outfit": "CBBE Body"}
        )
    assert respuesta == {"success": True, "message": "", "group": "CBBE", "key": _CLAVE, "outfit": "CBBE Body"}
    assert leer_ganadores(config_path) == {"CBBE": {_CLAVE: "CBBE Body"}}


async def test_la_gui_rechaza_payload_incompleto_o_sobrante(config_path: pathlib.Path) -> None:
    from sky_claw.app.orchestrator.tool_strategies.bodyslide import GuardarGanadorBodySlideStrategy

    estrategia = GuardarGanadorBodySlideStrategy(cableado=_cableado_con_ruta(config_path))
    assert (await estrategia.execute({"group": "CBBE", "key": _CLAVE}))["success"] is False
    assert (await estrategia.execute({"group": "CBBE", "key": _CLAVE, "outfit": "X", "extra": 1}))["success"] is False
    assert leer_ganadores(config_path) == {}


@pytest.mark.parametrize("grupo", ["CBBE ", "CON", "CBBE."])
async def test_la_gui_tampoco_guarda_un_grupo_fuera_del_contrato(config_path: pathlib.Path, grupo: str) -> None:
    from sky_claw.app.orchestrator.tool_strategies.bodyslide import GuardarGanadorBodySlideStrategy

    respuesta = await GuardarGanadorBodySlideStrategy(cableado=_cableado_con_ruta(config_path)).execute(
        {"group": grupo, "key": _CLAVE, "outfit": "CBBE Body"}
    )
    assert respuesta["success"] is False
    assert leer_ganadores(config_path) == {}


@pytest.mark.parametrize(
    "clave,outfit",
    [
        ("meshes\\nadie", "CBBE Body"),
        (_CLAVE, "Tercero"),
        (_OTRO_CLAVE, "CBBE Body"),
    ],
)
async def test_la_gui_tampoco_guarda_fuera_del_choque(config_path: pathlib.Path, clave: str, outfit: str) -> None:
    from sky_claw.app.orchestrator.tool_strategies.bodyslide import GuardarGanadorBodySlideStrategy

    with _catalogo(_conflicto()):
        respuesta = await GuardarGanadorBodySlideStrategy(cableado=_cableado_con_ruta(config_path)).execute(
            {"group": "CBBE", "key": clave, "outfit": outfit}
        )
    assert respuesta["success"] is False
    assert leer_ganadores(config_path) == {}


async def test_la_gui_sin_cableado_falla_cerrado() -> None:
    from sky_claw.app.orchestrator.tool_strategies.bodyslide import GuardarGanadorBodySlideStrategy

    respuesta = await GuardarGanadorBodySlideStrategy(cableado=None).execute(
        {"group": "CBBE", "key": _CLAVE, "outfit": "CBBE Body"}
    )
    assert respuesta["success"] is False
    assert respuesta["message"]


async def test_la_gui_sin_destino_falla_cerrado(config_path: pathlib.Path) -> None:
    from sky_claw.app.orchestrator.tool_strategies.bodyslide import GuardarGanadorBodySlideStrategy
    from sky_claw.local.tools.bodyslide_cableado import CableadoDeBodySlide

    cableado = CableadoDeBodySlide(
        runner=lambda: None, destino=None, presets=None, config_path=config_path, ganadores=None
    )
    respuesta = await GuardarGanadorBodySlideStrategy(cableado=cableado).execute(
        {"group": "CBBE", "key": _CLAVE, "outfit": "CBBE Body"}
    )
    assert respuesta["success"] is False
    assert leer_ganadores(config_path) == {}


# ---------------------------------------------------------------------------
# Equivalencia: ambas superficies aceptan y rechazan las mismas entradas
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "grupo,clave,outfit,esperado_ok",
    [
        ("CBBE", _CLAVE, "CBBE Body", True),
        ("CBBE ", _CLAVE, "CBBE Body", False),
        ("CON", _CLAVE, "CBBE Body", False),
        ("CBBE", "meshes\\nadie", "CBBE Body", False),
        ("CBBE", _CLAVE, "Tercero", False),
        ("CBBE", "", "CBBE Body", False),
        ("CBBE", _CLAVE, "", False),
    ],
)
async def test_ambas_superficies_validan_igual(
    config_path: pathlib.Path, grupo: str, clave: str, outfit: str, esperado_ok: bool
) -> None:
    """La misma entrada, el mismo veredicto en las dos superficies (D-N7)."""
    from sky_claw.app.agent.tools.bodyslide_tools import guardar_ganador_bodyslide
    from sky_claw.app.orchestrator.tool_strategies.bodyslide import GuardarGanadorBodySlideStrategy

    with _catalogo(_conflicto()):
        respuesta_agente = json.loads(
            await guardar_ganador_bodyslide(
                _hitl(Decision.APPROVED), config_path, group=grupo, key=clave, outfit=outfit, destino=_destino
            )
        )
        respuesta_gui = await GuardarGanadorBodySlideStrategy(cableado=_cableado_con_ruta(config_path)).execute(
            {"group": grupo, "key": clave, "outfit": outfit}
        )
    assert (respuesta_agente["success"] is True) == esperado_ok
    assert respuesta_gui["success"] == respuesta_agente["success"]
