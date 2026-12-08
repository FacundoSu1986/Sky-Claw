"""BodySlide PR 4b2b — la vista de elección de la GUI (D-H, D-I, D-J, D-J2, D-K, D-L del brief PR 4).

Brief: ``docs/design/specs/2026-12-06-bodyslide-pr4-brief.md`` §3 y §4 (fila 4b).

Propiedad del mecanismo: *el preset que se construye es el que el operador vio y confirmó*. La GUI no
manda nunca un ``run_bodyslide`` sin preset: el cartel de aprobación lo nombra y la corrida usa ESE
valor (review Codex #1122: congelar el preset antes de la aprobación). Con la barrera de contención baja
la vista solo guarda la elección: construir con un preset explícito lo rechazaría el runner antes del
spawn, así que no se le pide al operador una aprobación condenada.

Estos tests prueban el controlador sin NiceGUI (como el resto de las suites de ``ritual_runner``) y la
vista armada desde un catálogo sintético, de punta a punta por la strategy real.
"""

from __future__ import annotations

import ast
import asyncio
import pathlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from sky_claw.app.gui.controllers import ritual_runner
from sky_claw.app.gui.controllers.ritual_runner import (
    RITUAL_TOOL_MAP,
    STORE_KEY_RITUAL_FEEDBACK,
    STORE_KEY_RITUAL_IN_FLIGHT,
    eleccion_bodyslide_de,
    limpiar_eleccion_bodyslide,
    run_construir_bodyslide,
    run_eleccion_bodyslide,
    vista_de_eleccion_bodyslide,
)
from sky_claw.app.gui.state.reactive_store import ReactiveStore
from sky_claw.app.orchestrator.tool_dispatcher import build_orchestration_dispatcher
from sky_claw.app.orchestrator.tool_strategies.bodyslide import (
    MOTIVO_SIN_CABLEADO,
    ListarGruposBodySlideStrategy,
    RunBodySlideStrategy,
)
from sky_claw.app.orchestrator.tool_strategies.middleware import HitlGateMiddleware
from sky_claw.local.discovery.registry import EXTERNAL_TOOL_REGISTRY
from sky_claw.local.tools.bodyslide_cableado import CableadoDeBodySlide
from sky_claw.local.tools.bodyslide_catalogo import Catalogo
from tests._orchestration_dispatcher_dependencies import crear_dependencias_dispatcher
from tests.test_bodyslide_servicio_publicacion import (
    _CATALOGO,
    MOD_DEL_CATALOGO,
    Instancia,
    _declarar_presets,
    preset_base,
)

_SIN_EXE = SimpleNamespace(config=SimpleNamespace(bodyslide_exe=None, game_path=None))


def _cableado_sobre(instancia: Instancia, guardados: dict[str, str] | None = None) -> CableadoDeBodySlide:
    return CableadoDeBodySlide(
        runner=lambda: _SIN_EXE,
        destino=instancia.destino,
        presets=lambda: dict(guardados or {}),
        config_path=None,
    )


class _SupervisorDeLaGui:
    """El dispatcher REAL de la GUI detrás del ``dispatch_tool`` del supervisor."""

    def __init__(self, cableado: CableadoDeBodySlide | None) -> None:
        import dataclasses

        deps = dataclasses.replace(crear_dependencias_dispatcher(), bodyslide_cableado=cableado)
        self._dispatcher = build_orchestration_dispatcher(deps)
        self.llamadas: list[tuple[str, dict[str, Any]]] = []

    async def dispatch_tool(self, nombre: str, payload: dict[str, Any]) -> Any:
        self.llamadas.append((nombre, dict(payload)))
        return await self._dispatcher.dispatch(nombre, payload)


class _SupervisorGrabador:
    """Devuelve respuestas fijas por tool y graba qué se despachó."""

    def __init__(self, respuestas: dict[str, Any]) -> None:
        self._respuestas = respuestas
        self.llamadas: list[tuple[str, dict[str, Any]]] = []

    async def dispatch_tool(self, nombre: str, payload: dict[str, Any]) -> Any:
        self.llamadas.append((nombre, dict(payload)))
        respuesta = self._respuestas[nombre]
        if isinstance(respuesta, BaseException):
            raise respuesta
        return respuesta


# ---------------------------------------------------------------------------
# Lista de grupos (decisión del propietario: la vista ofrece los grupos del catálogo)
# ---------------------------------------------------------------------------


def test_el_catalogo_lista_sus_grupos_sin_repetir_y_ordenados() -> None:
    catalogo = Catalogo(sets=(), grupos={"UUNP": ("a",), "cbbe 3BA": ("b",), "CBBE": ()}, presets=(), fuentes=())
    assert catalogo.grupos() == ("CBBE", "cbbe 3BA", "UUNP")


async def test_la_lectura_de_grupos_devuelve_solo_los_que_el_runner_acepta(tmp_path: pathlib.Path) -> None:
    # Arrange: el catálogo sintético declara CBBE (de la instancia), UUNP y un grupo con un nombre que
    # Win32 recortaría (``Malo.``): ese nunca podría llegar a ``-g`` y no se ofrece.
    instancia = Instancia(tmp_path)
    instancia.declarar_grupo("UUNP", ["meshes/uunp/body.nif"])
    grupos_sueltos = instancia.mods / MOD_DEL_CATALOGO / _CATALOGO / "SliderGroups" / "Sueltos.xml"
    grupos_sueltos.write_text('<SliderGroups><Group name="Malo."/></SliderGroups>', encoding="utf-8")
    # Act
    respuesta = await ListarGruposBodySlideStrategy(
        cableado=_cableado_sobre(instancia), lock_manager=None, snapshot_manager=None
    ).execute({})
    # Assert
    assert respuesta == {"success": True, "message": "", "grupos": ["CBBE", "UUNP"]}


@pytest.mark.parametrize("payload", [{"group": "CBBE"}, {"x": 1}], ids=str)
async def test_la_lectura_de_grupos_rechaza_claves_sin_tocar_el_cableado(payload: dict[str, Any]) -> None:
    espia = MagicMock()
    cableado = CableadoDeBodySlide(runner=espia.runner, destino=espia.destino, presets=espia.presets, config_path=None)
    respuesta = await ListarGruposBodySlideStrategy(
        cableado=cableado, lock_manager=None, snapshot_manager=None
    ).execute(payload)
    assert respuesta["success"] is False
    assert respuesta["message"]
    assert espia.mock_calls == []


async def test_la_lectura_de_grupos_sin_cableado_falla_cerrado() -> None:
    respuesta = await ListarGruposBodySlideStrategy(cableado=None, lock_manager=None, snapshot_manager=None).execute({})
    assert respuesta == {"success": False, "message": MOTIVO_SIN_CABLEADO}


async def test_la_lectura_de_grupos_sin_perfil_dice_por_que() -> None:
    cableado = CableadoDeBodySlide(runner=lambda: _SIN_EXE, destino=lambda: None, presets=None, config_path=None)
    respuesta = await ListarGruposBodySlideStrategy(
        cableado=cableado, lock_manager=None, snapshot_manager=None
    ).execute({})
    assert respuesta["success"] is False
    assert "perfil" in respuesta["message"]


# ---------------------------------------------------------------------------
# La corrida de la GUI: preset obligatorio y cableado verificado antes de pedir aprobación
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("payload", [{"group": "CBBE"}, {"group": "CBBE", "preset": ""}], ids=str)
async def test_la_corrida_sin_preset_se_rechaza_antes_del_gate(payload: dict[str, Any]) -> None:
    """Review Codex #1122: sin preset en el payload, el cartel no puede nombrar lo que se construye."""
    espia = MagicMock()
    cableado = CableadoDeBodySlide(runner=espia.runner, destino=espia.destino, presets=espia.presets, config_path=None)
    estrategia = RunBodySlideStrategy(cableado=cableado, lock_manager=None, snapshot_manager=None)
    with pytest.raises(ValueError, match="preset"):
        estrategia.validate_for_approval(payload)
    respuesta = await estrategia.execute(payload)
    assert respuesta["success"] is False
    assert espia.mock_calls == []


def test_la_corrida_sin_cableado_se_rechaza_antes_de_pedir_aprobacion() -> None:
    """Review Qodo #1122: el operador no aprueba algo que la corrida no puede hacer."""
    estrategia = RunBodySlideStrategy(cableado=None, lock_manager=None, snapshot_manager=None)
    with pytest.raises(ValueError, match="no está disponible"):
        estrategia.validate_for_approval({"group": "CBBE", "preset": "Curvas"})


@pytest.mark.parametrize("barrera", [False, True], ids=["baja", "alta"])
def test_el_cartel_nombra_siempre_el_preset_del_payload(barrera: bool) -> None:
    estrategia = RunBodySlideStrategy(cableado=None, lock_manager=None, snapshot_manager=None)
    with patch("sky_claw.local.tools.bodyslide_service._CONTENCION_BODYSLIDE_VERIFICADA", barrera):
        texto = estrategia.describe_for_approval({"group": "CBBE", "preset": "Curvas"})
    assert texto == "Construir las mallas de BodySlide del grupo 'CBBE' con el preset 'Curvas'."


@pytest.mark.parametrize(
    ("nombre", "con_gate"),
    [("listar_grupos_bodyslide", False), ("run_bodyslide", True)],
)
def test_la_lista_de_grupos_no_pasa_por_el_gate(nombre: str, con_gate: bool) -> None:
    dispatcher = build_orchestration_dispatcher(crear_dependencias_dispatcher())
    assert any(isinstance(m, HitlGateMiddleware) for m in dispatcher._middleware[nombre]) is con_gate


# ---------------------------------------------------------------------------
# La tarjeta: BodySlide es un ritual de la grilla con su propia acción
# ---------------------------------------------------------------------------


def test_bodyslide_es_un_ritual_que_corre_run_bodyslide_con_el_campo_del_cableado() -> None:
    spec = EXTERNAL_TOOL_REGISTRY["bodyslide"]
    assert RITUAL_TOOL_MAP["bodyslide"] == "run_bodyslide"
    # El scanner lee la ruta del MISMO campo de config que resuelve el runner del cableado.
    assert spec.config_field == "bodyslide_exe"
    assert spec.installer_method is None


def test_la_tarjeta_de_bodyslide_abre_la_eleccion_y_nunca_corre_sin_preset() -> None:
    from sky_claw.app.gui.views.forge_dashboard import _RITUALS, _ritual_action

    assert "bodyslide" in {r["tool"] for r in _RITUALS}
    # «run» despacharía el payload genérico (sin grupo ni preset): la tarjeta abre la elección.
    assert _ritual_action("bodyslide", "available") == "elegir"
    assert _ritual_action("bodyslide", "missing") == "none"
    assert ritual_runner.payload_de_generar("bodyslide", None) is None


# ---------------------------------------------------------------------------
# El controlador: lecturas al slot de la pestaña
# ---------------------------------------------------------------------------


async def test_abrir_la_eleccion_publica_los_grupos_en_el_slot_de_la_pestana() -> None:
    store = ReactiveStore()
    supervisor = _SupervisorGrabador({"listar_grupos_bodyslide": {"success": True, "message": "", "grupos": ["CBBE"]}})
    await run_eleccion_bodyslide(supervisor=supervisor, store=store, tab_id="tab-A")
    assert supervisor.llamadas == [("listar_grupos_bodyslide", {})]
    assert eleccion_bodyslide_de(store, "tab-A") == {"grupos": ["CBBE"], "grupo": None, "eleccion": None, "error": None}
    assert eleccion_bodyslide_de(store, "tab-B") is None


async def test_elegir_un_grupo_lee_su_eleccion_y_conserva_los_grupos() -> None:
    store = ReactiveStore()
    eleccion = {
        "success": True,
        "message": "",
        "group": "CBBE",
        "verificados": ["Curvas"],
        "guardado": None,
        "sugerencia": {"preset": None, "origen": "ninguno"},
    }
    supervisor = _SupervisorGrabador(
        {
            "listar_grupos_bodyslide": {"success": True, "message": "", "grupos": ["CBBE", "UUNP"]},
            "leer_eleccion_bodyslide": eleccion,
        }
    )
    await run_eleccion_bodyslide(supervisor=supervisor, store=store, tab_id="tab-A")
    await run_eleccion_bodyslide(supervisor=supervisor, store=store, tab_id="tab-A", group="CBBE")
    assert supervisor.llamadas[-1] == ("leer_eleccion_bodyslide", {"group": "CBBE"})
    entrada = eleccion_bodyslide_de(store, "tab-A")
    assert entrada == {
        "grupos": ["CBBE", "UUNP"],
        "grupo": "CBBE",
        "pedido": "CBBE",
        "eleccion": eleccion,
        "error": None,
    }


class _SupervisorConEsperas:
    """Lee la elección de cada grupo, pero retiene la respuesta hasta que el test suelta su evento."""

    def __init__(self) -> None:
        self.esperas: dict[str, asyncio.Event] = {}

    async def dispatch_tool(self, nombre: str, payload: dict[str, Any]) -> Any:
        grupo = payload["group"]
        espera = self.esperas.setdefault(grupo, asyncio.Event())
        await espera.wait()
        return {
            "success": True,
            "message": "",
            "group": grupo,
            "verificados": [f"Preset de {grupo}"],
            "guardado": None,
            "sugerencia": {"preset": None, "origen": "ninguno"},
        }


async def test_una_lectura_tardia_de_un_grupo_abandonado_no_pisa_la_eleccion_actual() -> None:
    # Arrange: el operador pide CBBE y, antes de que responda, cambia a UUNP.
    store = ReactiveStore()
    ritual_runner._guardar_eleccion(
        store, "tab-A", {"grupos": ["CBBE", "UUNP"], "grupo": None, "eleccion": None, "error": None}
    )
    supervisor = _SupervisorConEsperas()
    supervisor.esperas["CBBE"] = asyncio.Event()
    supervisor.esperas["UUNP"] = asyncio.Event()
    lectura_cbbe = asyncio.create_task(
        run_eleccion_bodyslide(supervisor=supervisor, store=store, tab_id="tab-A", group="CBBE")
    )
    await asyncio.sleep(0)
    lectura_uunp = asyncio.create_task(
        run_eleccion_bodyslide(supervisor=supervisor, store=store, tab_id="tab-A", group="UUNP")
    )
    await asyncio.sleep(0)
    # Act: responde primero UUNP y después, tarde, CBBE.
    supervisor.esperas["UUNP"].set()
    await lectura_uunp
    supervisor.esperas["CBBE"].set()
    await lectura_cbbe
    # Assert: manda el último pedido del operador.
    entrada = eleccion_bodyslide_de(store, "tab-A")
    assert entrada is not None
    assert entrada["grupo"] == "UUNP"
    assert entrada["eleccion"]["verificados"] == ["Preset de UUNP"]


async def test_no_se_confirma_un_grupo_mientras_se_lee_otro() -> None:
    # Arrange: el panel todavía muestra CBBE, pero el operador ya pidió UUNP.
    store = ReactiveStore()
    eleccion = {"success": True, "message": "", "group": "CBBE", "verificados": ["Curvas"], "guardado": "Curvas"}
    ritual_runner._guardar_eleccion(
        store,
        "tab-A",
        {"grupos": ["CBBE", "UUNP"], "grupo": "CBBE", "pedido": "UUNP", "eleccion": eleccion, "error": None},
    )
    supervisor = _SupervisorGrabador({})
    # Act
    await run_construir_bodyslide("CBBE", "Curvas", construir=False, supervisor=supervisor, store=store, tab_id="tab-A")
    # Assert: no se guarda ni se despacha el grupo abandonado.
    assert supervisor.llamadas == []
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "warning"
    assert eleccion_bodyslide_de(store, "tab-A") is not None


@pytest.mark.parametrize(
    "respuesta",
    [
        {"success": False, "message": "no se pudo leer la vista del perfil"},
        {"status": "error", "reason": "BodySlideGroupListFailed", "details": "boom"},
        RuntimeError("boom"),
        "no soy un dict",
    ],
    ids=["fallo", "legacy", "excepcion", "invalida"],
)
async def test_una_lectura_fallida_queda_en_el_slot_con_su_motivo(respuesta: Any) -> None:
    store = ReactiveStore()
    supervisor = _SupervisorGrabador({"listar_grupos_bodyslide": respuesta})
    await run_eleccion_bodyslide(supervisor=supervisor, store=store, tab_id="tab-A")
    entrada = eleccion_bodyslide_de(store, "tab-A")
    assert entrada is not None
    assert entrada["grupos"] == []
    assert entrada["error"]


async def test_sin_supervisor_o_sin_pestana_avisa_y_no_despacha() -> None:
    store = ReactiveStore()
    await run_eleccion_bodyslide(supervisor=None, store=store, tab_id="tab-A")
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "negative"
    supervisor = _SupervisorGrabador({})
    await run_eleccion_bodyslide(supervisor=supervisor, store=store, tab_id=None)
    assert supervisor.llamadas == []
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "warning"


def test_el_slot_de_la_eleccion_se_escribe_desde_un_unico_lugar() -> None:
    """Un ``store.set`` suelto sobre esta clave haría un replace global y pisaría la elección de otra pestaña."""
    fuente = pathlib.Path(ritual_runner.__file__).read_text(encoding="utf-8")
    escrituras = [
        nodo
        for nodo in ast.walk(ast.parse(fuente))
        if isinstance(nodo, ast.Call)
        and isinstance(nodo.func, ast.Attribute)
        and nodo.func.attr == "set"
        and nodo.args
        and isinstance(nodo.args[0], ast.Name)
        and nodo.args[0].id == "STORE_KEY_BODYSLIDE_ELECCION"
    ]
    assert len(escrituras) == 1


def test_cerrar_la_eleccion_limpia_solo_la_pestana_propia() -> None:
    store = ReactiveStore()
    ritual_runner._escribir_elecciones(store, {"tab-A": {"grupos": []}, "tab-B": {"grupos": []}})
    limpiar_eleccion_bodyslide(store, "tab-A")
    assert eleccion_bodyslide_de(store, "tab-A") is None
    assert eleccion_bodyslide_de(store, "tab-B") == {"grupos": []}


# ---------------------------------------------------------------------------
# El controlador: confirmar (guardar y, con la barrera alta, construir)
# ---------------------------------------------------------------------------


@pytest.fixture
def barrera_alta() -> Any:
    """Construir solo se ofrece con la barrera de contención alta (el único camino con ``-p`` verificado)."""
    with patch("sky_claw.local.tools.bodyslide_service._CONTENCION_BODYSLIDE_VERIFICADA", True):
        yield


def _slot_con_eleccion(store: ReactiveStore, guardado: str | None) -> None:
    ritual_runner._escribir_elecciones(
        store,
        {
            "tab-A": {
                "grupos": ["CBBE"],
                "grupo": "CBBE",
                "eleccion": {"group": "CBBE", "verificados": ["Curvas", "Zeroed Sliders"], "guardado": guardado},
                "error": None,
            }
        },
    )


@pytest.mark.usefixtures("barrera_alta")
async def test_confirmar_un_preset_nuevo_lo_guarda_y_construye_con_ese_preset() -> None:
    store = ReactiveStore()
    _slot_con_eleccion(store, guardado=None)
    supervisor = _SupervisorGrabador(
        {
            "guardar_preset_bodyslide": {"success": True, "message": "", "group": "CBBE", "preset": "Curvas"},
            "run_bodyslide": {"success": True, "message": "", "estado_contrato": "SUCCESS"},
        }
    )
    await run_construir_bodyslide("CBBE", "Curvas", construir=True, supervisor=supervisor, store=store, tab_id="tab-A")
    assert supervisor.llamadas == [
        ("guardar_preset_bodyslide", {"group": "CBBE", "preset": "Curvas"}),
        ("run_bodyslide", {"group": "CBBE", "preset": "Curvas"}),
    ]
    # La elección se cierra: la corrida sigue por el canal de los rituales.
    assert eleccion_bodyslide_de(store, "tab-A") is None


@pytest.mark.usefixtures("barrera_alta")
async def test_confirmar_el_preset_ya_guardado_no_lo_reescribe() -> None:
    store = ReactiveStore()
    _slot_con_eleccion(store, guardado="Curvas")
    supervisor = _SupervisorGrabador({"run_bodyslide": {"success": True, "message": ""}})
    await run_construir_bodyslide("CBBE", "Curvas", construir=True, supervisor=supervisor, store=store, tab_id="tab-A")
    assert supervisor.llamadas == [("run_bodyslide", {"group": "CBBE", "preset": "Curvas"})]


@pytest.mark.usefixtures("barrera_alta")
async def test_si_el_guardado_falla_no_se_construye() -> None:
    store = ReactiveStore()
    _slot_con_eleccion(store, guardado=None)
    supervisor = _SupervisorGrabador({"guardar_preset_bodyslide": {"success": False, "message": "disco lleno"}})
    await run_construir_bodyslide("CBBE", "Curvas", construir=True, supervisor=supervisor, store=store, tab_id="tab-A")
    assert [nombre for nombre, _ in supervisor.llamadas] == ["guardar_preset_bodyslide"]
    feedback = store.get(STORE_KEY_RITUAL_FEEDBACK)
    assert feedback["type"] == "negative"
    assert "disco lleno" in feedback["text"]
    # La elección queda abierta para reintentar.
    assert eleccion_bodyslide_de(store, "tab-A") is not None


async def test_con_la_barrera_baja_no_se_pide_aprobacion_para_construir() -> None:
    """El runner rechazaría el preset explícito antes del spawn: no se le pide al operador una aprobación condenada."""
    store = ReactiveStore()
    _slot_con_eleccion(store, guardado=None)
    supervisor = _SupervisorGrabador({})
    with patch("sky_claw.local.tools.bodyslide_service._CONTENCION_BODYSLIDE_VERIFICADA", False):
        await run_construir_bodyslide(
            "CBBE", "Curvas", construir=True, supervisor=supervisor, store=store, tab_id="tab-A"
        )
    assert supervisor.llamadas == []
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "warning"
    assert eleccion_bodyslide_de(store, "tab-A") is not None


async def test_solo_guardar_no_construye_y_avisa() -> None:
    store = ReactiveStore()
    _slot_con_eleccion(store, guardado=None)
    supervisor = _SupervisorGrabador({"guardar_preset_bodyslide": {"success": True, "message": ""}})
    await run_construir_bodyslide("CBBE", "Curvas", construir=False, supervisor=supervisor, store=store, tab_id="tab-A")
    assert [nombre for nombre, _ in supervisor.llamadas] == ["guardar_preset_bodyslide"]
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "positive"
    assert eleccion_bodyslide_de(store, "tab-A") is None


@pytest.mark.parametrize(
    ("grupo", "preset"),
    [("UUNP", "Curvas"), ("CBBE", "Inventado"), ("CBBE", ""), (None, "Curvas")],
    ids=["otro-grupo", "fuera-de-la-lista", "vacio", "sin-grupo"],
)
@pytest.mark.usefixtures("barrera_alta")
async def test_solo_se_confirma_un_preset_de_la_lista_que_vio_el_operador(grupo: Any, preset: Any) -> None:
    store = ReactiveStore()
    _slot_con_eleccion(store, guardado=None)
    supervisor = _SupervisorGrabador({})
    await run_construir_bodyslide(grupo, preset, construir=True, supervisor=supervisor, store=store, tab_id="tab-A")
    assert supervisor.llamadas == []
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "warning"


@pytest.mark.usefixtures("barrera_alta")
async def test_con_un_ritual_en_curso_no_guarda_ni_construye() -> None:
    store = ReactiveStore()
    _slot_con_eleccion(store, guardado=None)
    store.set(STORE_KEY_RITUAL_IN_FLIGHT, True)
    supervisor = _SupervisorGrabador({})
    await run_construir_bodyslide("CBBE", "Curvas", construir=True, supervisor=supervisor, store=store, tab_id="tab-A")
    assert supervisor.llamadas == []
    assert store.get(STORE_KEY_RITUAL_FEEDBACK)["type"] == "warning"


# ---------------------------------------------------------------------------
# La vista con catálogo sintético, de punta a punta por la strategy real (ancla del brief, fila 4b)
# ---------------------------------------------------------------------------


async def _vista_desde_el_catalogo(
    tmp_path: pathlib.Path, *, guardados: dict[str, str] | None = None, barrera: bool = False
) -> dict[str, Any]:
    instancia = Instancia(tmp_path)
    _declarar_presets(
        instancia,
        '<Preset name="Curvas" set="CBBE-0"><Group name="CBBE"/></Preset>'
        '<Preset name="Curvy (CBBE)" set="CBBE-0"><Group name="CBBE"/></Preset>',
    )
    store = ReactiveStore()
    supervisor = _SupervisorDeLaGui(_cableado_sobre(instancia, guardados))
    await run_eleccion_bodyslide(supervisor=supervisor, store=store, tab_id="tab-A")
    await run_eleccion_bodyslide(supervisor=supervisor, store=store, tab_id="tab-A", group="CBBE")
    with patch("sky_claw.local.tools.bodyslide_service._CONTENCION_BODYSLIDE_VERIFICADA", barrera):
        return vista_de_eleccion_bodyslide(eleccion_bodyslide_de(store, "tab-A"))


async def test_la_vista_ofrece_solo_los_presets_verificados_del_catalogo(tmp_path: pathlib.Path) -> None:
    vista = await _vista_desde_el_catalogo(tmp_path)
    assert vista["grupos"] == ["CBBE"]
    assert vista["grupo"] == "CBBE"
    # «Curvy (CBBE)» existe pero el runner rechaza su nombre (D-J): no se ofrece.
    assert vista["opciones"] == [preset_base("CBBE"), "Curvas"]
    # Nada guardado, sin mods de cuerpo ni BodySlide.xml: nada marcado, el operador elige.
    assert vista["marcado"] is None
    assert vista["puede_confirmar"] is False
    assert vista["error"] is None


async def test_la_vista_marca_el_preset_guardado(tmp_path: pathlib.Path) -> None:
    vista = await _vista_desde_el_catalogo(tmp_path, guardados={"CBBE": "Curvas"})
    assert vista["marcado"] == "Curvas"
    assert "guardaste" in vista["nota"]
    assert vista["puede_confirmar"] is True


@pytest.mark.parametrize(("barrera", "construye"), [(False, False), (True, True)], ids=["baja", "alta"])
async def test_la_vista_solo_ofrece_construir_con_la_barrera_alta(
    tmp_path: pathlib.Path, barrera: bool, construye: bool
) -> None:
    vista = await _vista_desde_el_catalogo(tmp_path, guardados={"CBBE": "Curvas"}, barrera=barrera)
    assert vista["construccion_habilitada"] is construye


@pytest.mark.parametrize(
    ("origen", "fragmento"),
    [
        ("guardado", "guardaste"),
        ("mod_de_cuerpo", "OBody NG"),
        ("ultimo_de_bodyslide", "último"),
    ],
)
def test_cada_origen_de_la_sugerencia_tiene_su_nota(origen: str, fragmento: str) -> None:
    vista = vista_de_eleccion_bodyslide(
        {
            "grupos": ["CBBE"],
            "grupo": "CBBE",
            "eleccion": {
                "verificados": ["Zeroed Sliders"],
                "guardado": None,
                "sugerencia": {"preset": "Zeroed Sliders", "origen": origen},
            },
            "error": None,
        }
    )
    assert vista["marcado"] == "Zeroed Sliders"
    assert fragmento in vista["nota"]


def test_una_sugerencia_fuera_de_la_lista_no_se_marca() -> None:
    vista = vista_de_eleccion_bodyslide(
        {
            "grupos": ["CBBE"],
            "grupo": "CBBE",
            "eleccion": {"verificados": ["Curvas"], "guardado": None, "sugerencia": {"preset": "Otro", "origen": "x"}},
            "error": None,
        }
    )
    assert vista["marcado"] is None
    assert vista["puede_confirmar"] is False


def test_un_grupo_sin_presets_verificados_lo_dice() -> None:
    vista = vista_de_eleccion_bodyslide(
        {"grupos": ["CBBE"], "grupo": "CBBE", "eleccion": {"verificados": [], "guardado": None}, "error": None}
    )
    assert vista["opciones"] == []
    assert "No hay presets" in vista["nota"]


def test_sin_entrada_no_hay_vista() -> None:
    assert vista_de_eleccion_bodyslide(None) is None
