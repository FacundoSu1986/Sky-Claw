"""BodySlide PR 4c (D-N7, deuda F-03 de 4c-2) — el selector de ganador de la GUI.

Brief: ``docs/design/specs/2026-12-09-bodyslide-pr4c-brief.md`` §3, D-N7.

La vista muestra, al elegir el grupo, cada clave en conflicto con sus candidatos; el clic guarda
por la strategy ``guardar_ganador_bodyslide``, que es quien valida. El estado de cada choque sale de
``resolver_plan_de_seleccion``, la misma función con la que la corrida decide: la vista no puede dar
por elegido algo que la corrida rechazaría.
"""

from __future__ import annotations

import asyncio
import pathlib
from typing import Any
from unittest.mock import patch

import pytest

from sky_claw.app.gui.controllers import ritual_runner
from sky_claw.app.gui.controllers.ritual_runner import (
    STORE_KEY_RITUAL_FEEDBACK,
    STORE_KEY_RITUAL_IN_FLIGHT,
    eleccion_bodyslide_de,
    limpiar_eleccion_bodyslide,
    run_construir_bodyslide,
    run_eleccion_bodyslide,
    run_guardar_ganador_bodyslide,
    vista_de_eleccion_bodyslide,
)
from sky_claw.app.gui.state.reactive_store import ReactiveStore
from sky_claw.app.orchestrator.tool_strategies.bodyslide import LeerEleccionBodySlideStrategy
from sky_claw.local.tools.bodyslide_cableado import CableadoDeBodySlide
from sky_claw.local.tools.bodyslide_catalogo import ConflictoDeClave, ConflictoInterno, SalidasDeGrupo
from sky_claw.local.tools.bodyslide_presets import leer_ganadores, leer_presets
from sky_claw.local.tools.bodyslide_seleccion import choques_para_elegir, resolver_plan_de_seleccion
from tests.test_bodyslide_servicio_publicacion import MALLA, Instancia
from tests.test_bodyslide_vista_eleccion import _SIN_EXE, _SupervisorDeLaGui, _SupervisorGrabador

_CLAVE = "meshes\\armor\\body"


def _salidas(*conflictos: ConflictoDeClave, sin_clave: tuple[ConflictoInterno, ...] = ()) -> SalidasDeGrupo:
    return SalidasDeGrupo(
        grupo="CBBE",
        outfits=("A", "B"),
        nif=(),
        conflictos=(),
        conflictos_de_clave=conflictos,
        choques_sin_clave_comun=sin_clave,
    )


_CHOQUE = ConflictoDeClave(grafias=("Meshes\\Armor\\Body",), outfits=("A", "B"))


def _choques(salidas: SalidasDeGrupo, guardados: dict[str, str]) -> Any:
    """Como lo arma el servicio: el estado sale del plan de la corrida."""
    return choques_para_elegir(salidas, guardados, resolver_plan_de_seleccion(salidas, guardados))


# ---------------------------------------------------------------------------
# El estado de cada choque, con las reglas de la corrida
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("guardados", "guardado", "estado"),
    [
        ({}, None, "pendiente"),
        ({_CLAVE: "B"}, "B", "elegido"),
        ({_CLAVE.upper(): "B"}, "B", "elegido"),
        ({_CLAVE: "Borrado"}, "Borrado", "invalido"),
    ],
    ids=["sin-elegir", "elegido", "otra-grafia", "obsoleto"],
)
def test_cada_choque_dice_su_estado(guardados: dict[str, str], guardado: str | None, estado: str) -> None:
    assert _choques(_salidas(_CHOQUE), guardados) == {
        "choques": [{"clave": _CLAVE, "candidatos": ["A", "B"], "guardado": guardado, "estado": estado}],
        "sin_clave_comun": [],
    }


def test_un_choque_sin_clave_comun_no_ofrece_ninguna_eleccion() -> None:
    """D-N2: elegir no destrabaría la corrida, así que tampoco se ofrecen los choques con clave."""
    salidas = _salidas(_CHOQUE, sin_clave=(ConflictoInterno(salida="meshes/x_0.nif", outfits=("A", "B")),))
    assert _choques(salidas, {}) == {
        "choques": [],
        "sin_clave_comun": [{"salida": "meshes/x_0.nif", "outfits": ["A", "B"]}],
    }


# ---------------------------------------------------------------------------
# La lectura por la strategy de la elección, sobre un catálogo sintético
# ---------------------------------------------------------------------------


@pytest.fixture
def instancia(tmp_path: pathlib.Path) -> Instancia:
    instancia = Instancia(tmp_path / "mo2")
    # Dos outfits del grupo (CBBE-0 y CBBE-1) escriben la misma salida.
    instancia.declarar_grupo("CBBE", [MALLA, MALLA])
    return instancia


@pytest.fixture
def config_path(tmp_path: pathlib.Path) -> pathlib.Path:
    ruta = tmp_path / "config.toml"
    ruta.write_text('mo2_root = "D:/Modding/MO2"\n', encoding="utf-8")
    return ruta


def _cableado(instancia: Instancia, config_path: pathlib.Path) -> CableadoDeBodySlide:
    return CableadoDeBodySlide(
        runner=lambda: _SIN_EXE,
        destino=instancia.destino,
        presets=lambda: leer_presets(config_path),
        config_path=config_path,
        ganadores=lambda: leer_ganadores(config_path),
    )


async def _leer(cableado: CableadoDeBodySlide) -> dict[str, Any]:
    estrategia = LeerEleccionBodySlideStrategy(cableado=cableado, lock_manager=None, snapshot_manager=None)
    return await estrategia.execute({"group": "CBBE"})


async def test_la_lectura_trae_los_choques_del_grupo(instancia: Instancia, config_path: pathlib.Path) -> None:
    respuesta = await _leer(_cableado(instancia, config_path))
    assert respuesta["success"] is True
    [choque] = respuesta["ganadores"]["choques"]
    assert choque["candidatos"] == ["CBBE-0", "CBBE-1"]
    assert (choque["guardado"], choque["estado"]) == (None, "pendiente")
    assert respuesta["ganadores"]["error"] is None


async def test_unos_ganadores_ilegibles_no_tiran_la_lista_de_presets(
    instancia: Instancia, config_path: pathlib.Path
) -> None:
    config_path.write_text('bodyslide_ganadores = "roto"\n', encoding="utf-8")
    respuesta = await _leer(_cableado(instancia, config_path))
    assert respuesta["success"] is True
    assert respuesta["verificados"]
    assert respuesta["ganadores"]["choques"] == []
    assert respuesta["ganadores"]["error"]


# ---------------------------------------------------------------------------
# De punta a punta: el clic guarda por el dispatcher y la vista lo refleja
# ---------------------------------------------------------------------------


async def test_el_clic_guarda_el_ganador_que_la_corrida_va_a_leer(
    instancia: Instancia, config_path: pathlib.Path
) -> None:
    store = ReactiveStore()
    supervisor = _SupervisorDeLaGui(_cableado(instancia, config_path))
    await run_eleccion_bodyslide(supervisor=supervisor, store=store, tab_id="tab-A")
    await run_eleccion_bodyslide(supervisor=supervisor, store=store, tab_id="tab-A", group="CBBE")
    vista = vista_de_eleccion_bodyslide(eleccion_bodyslide_de(store, "tab-A"))
    assert vista is not None
    [choque] = vista["choques"]
    assert choque["marcado"] is None

    await run_guardar_ganador_bodyslide(
        "CBBE", choque["clave"], "CBBE-1", supervisor=supervisor, store=store, tab_id="tab-A"
    )

    assert ("guardar_ganador_bodyslide", {"group": "CBBE", "key": choque["clave"], "outfit": "CBBE-1"}) in (
        supervisor.llamadas
    )
    assert leer_ganadores(config_path) == {"CBBE": {choque["clave"]: "CBBE-1"}}
    vista = vista_de_eleccion_bodyslide(eleccion_bodyslide_de(store, "tab-A"))
    assert vista is not None
    assert vista["choques"][0]["marcado"] == "CBBE-1"
    assert vista["guardando"] is False
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "positive"


# ---------------------------------------------------------------------------
# El controlador
# ---------------------------------------------------------------------------


def _eleccion(estado: str = "pendiente", guardado: str | None = None) -> dict[str, Any]:
    return {
        "success": True,
        "message": "",
        "group": "CBBE",
        "verificados": ["Curvas"],
        "guardado": "Curvas",
        "ganadores": {
            "choques": [{"clave": _CLAVE, "candidatos": ["A", "B"], "guardado": guardado, "estado": estado}],
            "sin_clave_comun": [],
            "error": None,
        },
    }


def _slot(store: ReactiveStore, **cambios: Any) -> None:
    entrada = {"grupos": ["CBBE"], "grupo": "CBBE", "pedido": "CBBE", "eleccion": _eleccion(), "error": None}
    ritual_runner._escribir_elecciones(store, {"tab-A": {**entrada, **cambios}})


@pytest.mark.parametrize(
    ("grupo", "clave", "outfit"),
    [("UUNP", _CLAVE, "A"), ("CBBE", "otra", "A"), ("CBBE", _CLAVE, "C"), (None, _CLAVE, "A")],
    ids=["otro-grupo", "clave-no-mostrada", "outfit-no-mostrado", "sin-grupo"],
)
async def test_solo_se_guarda_una_opcion_que_la_pestana_mostro(grupo: Any, clave: str, outfit: str) -> None:
    store = ReactiveStore()
    _slot(store)
    supervisor = _SupervisorGrabador({})
    await run_guardar_ganador_bodyslide(grupo, clave, outfit, supervisor=supervisor, store=store, tab_id="tab-A")
    assert supervisor.llamadas == []
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "warning"


@pytest.mark.parametrize("bloqueo", ["ritual", "guardado", "otro-pedido"])
async def test_no_se_guarda_con_algo_en_curso(bloqueo: str) -> None:
    store = ReactiveStore()
    _slot(store, **{"guardando": bloqueo == "guardado", "pedido": "UUNP" if bloqueo == "otro-pedido" else "CBBE"})
    if bloqueo == "ritual":
        store.set(STORE_KEY_RITUAL_IN_FLIGHT, True)
    supervisor = _SupervisorGrabador({})
    await run_guardar_ganador_bodyslide("CBBE", _CLAVE, "A", supervisor=supervisor, store=store, tab_id="tab-A")
    assert supervisor.llamadas == []
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "warning"


async def test_un_segundo_clic_mientras_se_guarda_no_despacha() -> None:
    store = ReactiveStore()
    _slot(store)
    soltar = asyncio.Event()
    llamadas: list[str] = []

    class _Lento:
        async def dispatch_tool(self, nombre: str, payload: dict[str, Any]) -> Any:
            llamadas.append(nombre)
            await soltar.wait()
            return (
                _eleccion("elegido", "A") if nombre == "leer_eleccion_bodyslide" else {"success": True, "message": ""}
            )

    primero = asyncio.create_task(
        run_guardar_ganador_bodyslide("CBBE", _CLAVE, "A", supervisor=_Lento(), store=store, tab_id="tab-A")
    )
    await asyncio.sleep(0)
    await run_guardar_ganador_bodyslide("CBBE", _CLAVE, "B", supervisor=_Lento(), store=store, tab_id="tab-A")
    soltar.set()
    await primero
    assert llamadas == ["guardar_ganador_bodyslide", "leer_eleccion_bodyslide"]


async def test_un_guardado_fallido_avisa_y_relee_lo_que_hay_en_disco() -> None:
    store = ReactiveStore()
    _slot(store)
    supervisor = _SupervisorGrabador(
        {
            "guardar_ganador_bodyslide": {"success": False, "message": "disco lleno"},
            "leer_eleccion_bodyslide": _eleccion(),
        }
    )
    await run_guardar_ganador_bodyslide("CBBE", _CLAVE, "A", supervisor=supervisor, store=store, tab_id="tab-A")
    feedback = store.get(STORE_KEY_RITUAL_FEEDBACK)
    assert feedback["type"] == "negative"
    assert "disco lleno" in feedback["text"]
    assert [n for n, _ in supervisor.llamadas] == ["guardar_ganador_bodyslide", "leer_eleccion_bodyslide"]
    entrada = eleccion_bodyslide_de(store, "tab-A")
    assert entrada is not None and not entrada.get("guardando")


async def test_cerrar_el_panel_mientras_se_guarda_no_lo_reabre() -> None:
    store = ReactiveStore()
    _slot(store)

    class _Cierra:
        async def dispatch_tool(self, nombre: str, payload: dict[str, Any]) -> Any:
            limpiar_eleccion_bodyslide(store, "tab-A")
            return {"success": True, "message": ""}

    await run_guardar_ganador_bodyslide("CBBE", _CLAVE, "A", supervisor=_Cierra(), store=store, tab_id="tab-A")
    assert eleccion_bodyslide_de(store, "tab-A") is None


# ---------------------------------------------------------------------------
# Reapertura tras una corrida que frenó
# ---------------------------------------------------------------------------


async def _forjar(estado_contrato: str, eleccion: dict[str, Any]) -> tuple[ReactiveStore, _SupervisorGrabador]:
    store = ReactiveStore()
    _slot(store)
    supervisor = _SupervisorGrabador(
        {
            "run_bodyslide": {"success": False, "message": "frenó", "estado_contrato": estado_contrato},
            "listar_grupos_bodyslide": {"success": True, "message": "", "grupos": ["CBBE"]},
            "leer_eleccion_bodyslide": eleccion,
        }
    )
    with patch("sky_claw.local.tools.bodyslide_service._CONTENCION_BODYSLIDE_VERIFICADA", True):
        await run_construir_bodyslide(
            "CBBE", "Curvas", construir=True, supervisor=supervisor, store=store, tab_id="tab-A"
        )
    return store, supervisor


@pytest.mark.parametrize(
    ("estado_contrato", "estado"), [("CONFLICT_IN_GROUP", "pendiente"), ("PRECONDITION_FAILED", "invalido")]
)
async def test_una_corrida_que_frena_por_un_choque_reabre_el_selector(estado_contrato: str, estado: str) -> None:
    store, _ = await _forjar(estado_contrato, _eleccion(estado, "Viejo" if estado == "invalido" else None))
    vista = vista_de_eleccion_bodyslide(eleccion_bodyslide_de(store, "tab-A"))
    assert vista is not None
    assert vista["grupo"] == "CBBE"
    assert vista["choques"][0]["candidatos"] == ["A", "B"]
    # El motivo de la corrida sigue visible.
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] != "positive"


async def test_sin_choques_por_resolver_no_se_reabre() -> None:
    store, _ = await _forjar("PRECONDITION_FAILED", _eleccion("elegido", "A"))
    assert eleccion_bodyslide_de(store, "tab-A") is None


async def test_otro_fallo_de_la_corrida_no_lee_ni_reabre() -> None:
    store, supervisor = await _forjar("EXECUTION_ERROR", _eleccion())
    assert [n for n, _ in supervisor.llamadas] == ["run_bodyslide"]
    assert eleccion_bodyslide_de(store, "tab-A") is None


# ---------------------------------------------------------------------------
# La vista pura
# ---------------------------------------------------------------------------


def _vista(ganadores: dict[str, Any]) -> dict[str, Any]:
    eleccion = {**_eleccion(), "ganadores": ganadores}
    vista = vista_de_eleccion_bodyslide({"grupos": ["CBBE"], "grupo": "CBBE", "eleccion": eleccion, "error": None})
    assert vista is not None
    return vista


def test_la_vista_no_sugiere_ganador_y_avisa_el_obsoleto() -> None:
    vista = _vista(_eleccion("invalido", "Viejo")["ganadores"])
    [choque] = vista["choques"]
    assert choque["marcado"] is None
    assert "Viejo" in choque["aviso"]


def test_la_vista_explica_el_choque_sin_clave_comun() -> None:
    vista = _vista(
        {"choques": [], "sin_clave_comun": [{"salida": "meshes/x_0.nif", "outfits": ["A", "B"]}], "error": None}
    )
    assert vista["choques"] == []
    [linea] = vista["sin_clave_comun"]
    assert "meshes/x_0.nif" in linea and "A, B" in linea


def test_la_vista_muestra_por_que_no_pudo_leer_los_choques() -> None:
    vista = _vista({"choques": [], "sin_clave_comun": [], "error": "catálogo ilegible"})
    assert vista["error_de_choques"] == "catálogo ilegible"


def test_el_panel_y_la_pagina_cablean_el_clic() -> None:
    """El callback que el panel pide es el que la página registra."""
    # Se leen sin importarlos: importar la página entera no hace falta para mirar el cableado.
    gui = pathlib.Path(ritual_runner.__file__).parents[1]
    vista = (gui / "views" / "forge_dashboard.py").read_text(encoding="utf-8")
    pagina = (gui / "sky_claw_gui.py").read_text(encoding="utf-8")
    assert '_cb(callbacks, "on_bodyslide_ganador")' in vista
    assert '_BODYSLIDE_CALLBACKS.get("ganador")' in vista
    assert 'callbacks["on_bodyslide_ganador"]' in pagina
    assert "run_guardar_ganador_bodyslide(" in pagina
