"""BodySlide PR 4b2a — la superficie GUI de BodySlide en el dispatcher (D-L del brief PR 4).

Brief: ``docs/design/specs/2026-12-06-bodyslide-pr4-brief.md`` §3.

Propiedad del mecanismo: *el preset efectivo y el destino son conocidos solo si TODAS las superficies los
resuelven en el mismo lugar*. El agente LLM (``AsyncToolRegistry``) y la GUI (dispatcher del supervisor)
consumen el MISMO ``CableadoDeBodySlide``. Estos tests enumeran, no muestrean:

- todo ``BodySlidePipelineService(...)`` del paquete se construye con el mismo juego de argumentos;
- los llamadores de ``ejecutar`` están congelados por igualdad literal;
- lo que guarda una superficie lo lee la otra, en las dos direcciones.
"""

from __future__ import annotations

import ast
import json
import pathlib
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.orchestrator.tool_dispatcher import build_orchestration_dispatcher
from sky_claw.app.orchestrator.tool_strategies.bodyslide import (
    MOTIVO_SIN_CABLEADO,
    GuardarPresetBodySlideStrategy,
    LeerEleccionBodySlideStrategy,
    RunBodySlideStrategy,
)
from sky_claw.app.orchestrator.tool_strategies.middleware import HitlGateMiddleware
from sky_claw.app.security.hitl import Decision
from sky_claw.local.tools.bodyslide_cableado import CableadoDeBodySlide
from sky_claw.local.tools.bodyslide_presets import leer_presets
from sky_claw.local.tools.bodyslide_service import EstadoBodySlide, ResultadoDelServicio
from tests._orchestration_dispatcher_dependencies import crear_dependencias_dispatcher
from tests.test_bodyslide_servicio_publicacion import Instancia, _declarar_presets, preset_base

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
_PAQUETE = _RAIZ / "sky_claw"
_TOML_DE_USUARIO = 'mo2_root = "D:/Modding/MO2"\nbodyslide_exe = "D:/Tools/BodySlide x64.exe"\n'

#: Los argumentos con los que TODA superficie construye el servicio. Un argumento nuevo en una sola
#: superficie (o uno que falte) es exactamente el hermano que este test existe para atajar.
ARGUMENTOS_DEL_SERVICIO = {"runner", "lock_manager", "snapshot_manager", "publicacion", "presets"}

#: Quién corre BodySlide de verdad: la tool del agente y la strategy de la GUI. Nadie más.
LLAMADORES_DE_EJECUTAR = {
    ("sky_claw/app/agent/tools/system_tools.py", "run_bodyslide_batch"),
    ("sky_claw/app/orchestrator/tool_strategies/bodyslide.py", "RunBodySlideStrategy.execute"),
}


def _archivos_del_paquete() -> list[pathlib.Path]:
    return sorted(_PAQUETE.rglob("*.py"))


def _relativo(ruta: pathlib.Path) -> str:
    return ruta.relative_to(_RAIZ).as_posix()


class _ConCalificador(ast.NodeVisitor):
    """Recorre el árbol anotando el nombre calificado (``Clase.metodo``) de cada llamada."""

    def __init__(self) -> None:
        self.pila: list[str] = []
        self.llamadas: list[tuple[str, ast.Call]] = []

    def _entrar(self, nodo: ast.AST, nombre: str) -> None:
        self.pila.append(nombre)
        self.generic_visit(nodo)
        self.pila.pop()

    def visit_ClassDef(self, nodo: ast.ClassDef) -> None:
        self._entrar(nodo, nodo.name)

    def visit_FunctionDef(self, nodo: ast.FunctionDef) -> None:
        self._entrar(nodo, nodo.name)

    def visit_AsyncFunctionDef(self, nodo: ast.AsyncFunctionDef) -> None:
        self._entrar(nodo, nodo.name)

    def visit_Call(self, nodo: ast.Call) -> None:
        self.llamadas.append((".".join(self.pila), nodo))
        self.generic_visit(nodo)


def _llamadas(ruta: pathlib.Path) -> list[tuple[str, ast.Call]]:
    visitante = _ConCalificador()
    visitante.visit(ast.parse(ruta.read_text(encoding="utf-8")))
    return visitante.llamadas


def _importa_el_servicio(ruta: pathlib.Path) -> bool:
    return "bodyslide_service" in ruta.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Anclas por AST: mismos argumentos, llamadores congelados
# ---------------------------------------------------------------------------


def test_toda_construccion_del_servicio_usa_los_mismos_argumentos() -> None:
    # Arrange / Act
    construcciones: dict[str, set[str]] = {}
    for ruta in _archivos_del_paquete():
        for donde, llamada in _llamadas(ruta):
            if isinstance(llamada.func, ast.Name) and llamada.func.id == "BodySlidePipelineService":
                assert not llamada.args, f"{_relativo(ruta)}:{donde} construye el servicio con posicionales"
                construcciones[f"{_relativo(ruta)}:{donde}"] = {k.arg for k in llamada.keywords if k.arg}
    # Assert: las dos superficies, y las dos con el juego completo.
    assert set(construcciones) == {
        "sky_claw/app/agent/tools/system_tools.py:run_bodyslide_batch",
        "sky_claw/app/orchestrator/tool_strategies/bodyslide.py:_servicio",
    }
    for sitio, argumentos in construcciones.items():
        assert argumentos == ARGUMENTOS_DEL_SERVICIO, f"{sitio}: {sorted(argumentos)}"


def test_los_llamadores_de_ejecutar_estan_congelados() -> None:
    # Arrange / Act: toda llamada ``<algo>.ejecutar(...)`` de los módulos que importan el servicio.
    llamadores: set[tuple[str, str]] = set()
    for ruta in _archivos_del_paquete():
        if not _importa_el_servicio(ruta):
            continue
        for donde, llamada in _llamadas(ruta):
            if isinstance(llamada.func, ast.Attribute) and llamada.func.attr == "ejecutar":
                llamadores.add((_relativo(ruta), donde))
    # Assert
    assert llamadores == LLAMADORES_DE_EJECUTAR


def test_las_dos_corridas_pasan_grupo_preset_y_morfos_por_nombre() -> None:
    # La strategy y la tool del agente llaman a ``ejecutar`` con las mismas tres claves.
    for archivo, donde in LLAMADORES_DE_EJECUTAR:
        llamadas = [
            c
            for d, c in _llamadas(_RAIZ / archivo)
            if d == donde and isinstance(c.func, ast.Attribute) and c.func.attr == "ejecutar"
        ]
        assert len(llamadas) == 1, (archivo, donde)
        assert {k.arg for k in llamadas[0].keywords} == {"group", "preset", "build_morphs"}, (archivo, donde)


# ---------------------------------------------------------------------------
# El cableado: un solo origen
# ---------------------------------------------------------------------------


def _registry(config_path: pathlib.Path | None, *, hitl: Any = None) -> Any:
    from sky_claw.app.agent.tools import AsyncToolRegistry

    return AsyncToolRegistry(
        registry=MagicMock(),
        mo2=MagicMock(),
        sync_engine=MagicMock(),
        loot_exe=None,
        hitl=hitl if hitl is not None else MagicMock(),
        config_path=config_path,
    )


def test_el_cableado_publicado_envuelve_los_resolvedores_del_registry(tmp_path: pathlib.Path) -> None:
    # Arrange
    ruta = tmp_path / "config.toml"
    ruta.write_text(_TOML_DE_USUARIO, encoding="utf-8")
    reg = _registry(ruta)
    # Act
    cableado = reg.bodyslide_cableado
    # Assert: los mismos métodos que usa ``run_bodyslide`` del agente, no copias.
    assert cableado.runner == reg._resolve_bodyslide_runner
    assert cableado.destino == reg._resolve_bodyslide_destino
    assert cableado.config_path == ruta
    assert cableado.presets is not None


def test_sin_ruta_de_config_el_cableado_no_tiene_lector_ni_donde_guardar() -> None:
    cableado = _registry(None).bodyslide_cableado
    assert cableado.presets is None
    assert cableado.config_path is None


async def test_run_bodyslide_del_agente_consume_el_cableado_que_publica(tmp_path: pathlib.Path) -> None:
    # Arrange: el agente lanza con el runner, el destino y los presets de SU cableado.
    reg = _registry(tmp_path / "config.toml")
    runner = object()
    with (
        patch.object(type(reg), "_resolve_bodyslide_runner", lambda _self: runner),
        patch("sky_claw.app.agent.tools.iniciar_run_bodyslide", new=AsyncMock(return_value="{}")) as iniciar,
    ):
        # Act
        await reg._iniciar_run_bodyslide(group="CBBE", output_path="x", preset=None, build_morphs=True)
    # Assert
    args, kwargs = iniciar.call_args
    assert args[1] is runner
    assert kwargs["destino"] == reg._resolve_bodyslide_destino
    assert kwargs["presets"] is not None


def test_app_context_y_el_bootloader_entregan_el_cableado_del_registry() -> None:
    # El MISMO objeto que publica el registry llega al supervisor de la GUI; no hay otra resolución.
    contexto = (_PAQUETE / "app_context.py").read_text(encoding="utf-8")
    bootloader = (_PAQUETE / "app" / "gui" / "_bootloader.py").read_text(encoding="utf-8")
    assert "self.bodyslide_cableado = tool_registry.bodyslide_cableado" in contexto
    assert "bodyslide_cableado=ctx.bodyslide_cableado" in bootloader


# ---------------------------------------------------------------------------
# Paridad GUI ↔ agente sobre el preset guardado
# ---------------------------------------------------------------------------


@pytest.fixture
def config_path(tmp_path: pathlib.Path) -> pathlib.Path:
    ruta = tmp_path / "config.toml"
    ruta.write_text(_TOML_DE_USUARIO, encoding="utf-8")
    return ruta


async def test_lo_que_guarda_la_gui_lo_lee_el_agente(config_path: pathlib.Path) -> None:
    # Arrange
    reg = _registry(config_path)
    estrategia = GuardarPresetBodySlideStrategy(cableado=reg.bodyslide_cableado)
    # Act
    respuesta = await estrategia.execute({"group": "CBBE", "preset": "Curvas"})
    # Assert: el lector del agente (el mismo que recibe su servicio) y el disco ven el par.
    assert respuesta == {"success": True, "message": "", "group": "CBBE", "preset": "Curvas"}
    assert reg.bodyslide_cableado.presets is not None
    assert reg.bodyslide_cableado.presets() == {"CBBE": "Curvas"}
    assert leer_presets(config_path) == {"CBBE": "Curvas"}
    # El resto del TOML del usuario sobrevive.
    assert 'mo2_root = "D:/Modding/MO2"' in config_path.read_text(encoding="utf-8")


async def test_lo_que_guarda_el_agente_lo_ve_la_vista_de_la_gui(tmp_path: pathlib.Path) -> None:
    # Arrange: instancia MO2 sintética con el preset base del grupo verificado.
    instancia = Instancia(tmp_path / "mo2")
    ruta = tmp_path / "config.toml"
    ruta.write_text(_TOML_DE_USUARIO, encoding="utf-8")
    hitl = MagicMock()
    hitl.request_approval = AsyncMock(return_value=Decision.APPROVED)
    reg = _registry(ruta, hitl=hitl)
    respuesta = json.loads(await reg.execute("save_bodyslide_preset", {"group": "CBBE", "preset": preset_base("CBBE")}))
    assert respuesta["success"] is True
    cableado = CableadoDeBodySlide(
        runner=lambda: SimpleNamespace(config=SimpleNamespace(bodyslide_exe=None, game_path=None)),
        destino=instancia.destino,
        presets=reg.bodyslide_cableado.presets,
        config_path=ruta,
    )
    estrategia = LeerEleccionBodySlideStrategy(cableado=cableado, lock_manager=None, snapshot_manager=None)
    # Act
    eleccion = await estrategia.execute({"group": "CBBE"})
    # Assert
    assert eleccion["success"] is True
    assert eleccion["guardado"] == preset_base("CBBE")
    assert eleccion["sugerencia"] == {"preset": preset_base("CBBE"), "origen": "guardado"}


# ---------------------------------------------------------------------------
# Comportamiento de las strategies
# ---------------------------------------------------------------------------


def _cableado_espia(**reemplazos: Any) -> tuple[CableadoDeBodySlide, MagicMock]:
    espia = MagicMock()
    valores: dict[str, Any] = {
        "runner": espia.runner,
        "destino": espia.destino,
        "presets": espia.presets,
        "config_path": None,
    }
    valores.update(reemplazos)
    return CableadoDeBodySlide(**valores), espia


_PAYLOADS_INVALIDOS_DE_LECTURA = [{}, {"group": ""}, {"group": 3}, {"group": "CBBE", "preset": "x"}]
_PAYLOADS_INVALIDOS_DE_GUARDADO = [
    {},
    {"group": "CBBE"},
    {"group": "CBBE", "preset": 3},
    {"group": "CBBE", "preset": "x", "otro": 1},
]
_PAYLOADS_INVALIDOS_DE_CORRIDA = [
    {},
    {"group": " "},
    {"group": "CBBE", "preset": 3},
    {"group": "CBBE", "build_morphs": "si"},
    {"group": "CBBE", "output_path": "C:/x"},
]


@pytest.mark.parametrize("payload", _PAYLOADS_INVALIDOS_DE_LECTURA, ids=str)
async def test_la_lectura_rechaza_payloads_invalidos_sin_tocar_el_cableado(payload: dict[str, Any]) -> None:
    cableado, espia = _cableado_espia()
    respuesta = await LeerEleccionBodySlideStrategy(
        cableado=cableado, lock_manager=None, snapshot_manager=None
    ).execute(payload)
    assert respuesta["success"] is False
    assert respuesta["message"]
    assert espia.mock_calls == []


@pytest.mark.parametrize("payload", _PAYLOADS_INVALIDOS_DE_GUARDADO, ids=str)
async def test_el_guardado_rechaza_payloads_invalidos_sin_escribir(
    payload: dict[str, Any], config_path: pathlib.Path
) -> None:
    antes = config_path.read_bytes()
    cableado, espia = _cableado_espia(config_path=config_path)
    respuesta = await GuardarPresetBodySlideStrategy(cableado=cableado).execute(payload)
    assert respuesta["success"] is False
    assert config_path.read_bytes() == antes
    assert espia.mock_calls == []


async def test_el_guardado_rechaza_un_par_no_guardable_sin_escribir(config_path: pathlib.Path) -> None:
    antes = config_path.read_bytes()
    cableado, _ = _cableado_espia(config_path=config_path)
    respuesta = await GuardarPresetBodySlideStrategy(cableado=cableado).execute({"group": "CBBE", "preset": " "})
    assert respuesta["success"] is False
    assert config_path.read_bytes() == antes


async def test_el_guardado_sin_ruta_de_config_falla_cerrado() -> None:
    cableado, _ = _cableado_espia(config_path=None)
    respuesta = await GuardarPresetBodySlideStrategy(cableado=cableado).execute({"group": "CBBE", "preset": "x"})
    assert respuesta["success"] is False


@pytest.mark.parametrize("payload", _PAYLOADS_INVALIDOS_DE_CORRIDA, ids=str)
async def test_la_corrida_rechaza_payloads_invalidos_antes_del_gate_y_sin_correr(payload: dict[str, Any]) -> None:
    cableado, espia = _cableado_espia()
    estrategia = RunBodySlideStrategy(cableado=cableado, lock_manager=None, snapshot_manager=None)
    with pytest.raises(ValueError):
        estrategia.validate_for_approval(payload)
    respuesta = await estrategia.execute(payload)
    assert respuesta["success"] is False
    assert espia.mock_calls == []


@pytest.mark.parametrize(
    ("estrategia", "payload"),
    [
        (LeerEleccionBodySlideStrategy(cableado=None, lock_manager=None, snapshot_manager=None), {"group": "CBBE"}),
        (GuardarPresetBodySlideStrategy(cableado=None), {"group": "CBBE", "preset": "x"}),
        (RunBodySlideStrategy(cableado=None, lock_manager=None, snapshot_manager=None), {"group": "CBBE"}),
    ],
    ids=["leer", "guardar", "correr"],
)
async def test_sin_cableado_las_tres_fallan_cerrado(estrategia: Any, payload: dict[str, Any]) -> None:
    assert await estrategia.execute(payload) == {"success": False, "message": MOTIVO_SIN_CABLEADO}


async def test_la_lectura_devuelve_la_lista_verificada_y_la_sugerencia(tmp_path: pathlib.Path) -> None:
    # Arrange: catálogo sintético con dos presets del grupo, nada guardado.
    instancia = Instancia(tmp_path)
    _declarar_presets(instancia, '<Preset name="Curvas" set="CBBE-0"><Group name="CBBE"/></Preset>')
    cableado, _ = _cableado_espia(
        runner=lambda: SimpleNamespace(config=SimpleNamespace(bodyslide_exe=None, game_path=None)),
        destino=instancia.destino,
        presets=lambda: {},
    )
    # Act
    respuesta = await LeerEleccionBodySlideStrategy(
        cableado=cableado, lock_manager=None, snapshot_manager=None
    ).execute({"group": "CBBE"})
    # Assert
    assert respuesta["success"] is True
    assert respuesta["message"] == ""
    assert sorted(respuesta["verificados"]) == sorted([preset_base("CBBE"), "Curvas"])
    assert respuesta["guardado"] is None
    assert respuesta["sugerencia"] == {"preset": None, "origen": "ninguno"}


async def test_la_corrida_llama_a_ejecutar_con_el_payload_y_resuelve_fuera_del_loop() -> None:
    # Arrange
    hilo_del_loop = threading.get_ident()
    hilos: dict[str, int] = {}
    lector = MagicMock()

    def runner() -> str:
        hilos["runner"] = threading.get_ident()
        return "runner"

    def destino() -> str:
        hilos["destino"] = threading.get_ident()
        return "destino"

    cableado = CableadoDeBodySlide(runner=runner, destino=destino, presets=lector, config_path=None)
    servicio = MagicMock()
    servicio.ejecutar = AsyncMock(
        return_value=ResultadoDelServicio(estado=EstadoBodySlide.SUCCESS, payload={"success": True, "message": ""})
    )
    with patch("sky_claw.local.tools.bodyslide_service.BodySlidePipelineService", return_value=servicio) as clase:
        # Act
        respuesta = await RunBodySlideStrategy(cableado=cableado, lock_manager="lm", snapshot_manager="sm").execute(
            {"group": "CBBE", "preset": "Curvas", "build_morphs": False}
        )
    # Assert
    clase.assert_called_once_with(
        runner="runner", lock_manager="lm", snapshot_manager="sm", publicacion="destino", presets=lector
    )
    servicio.ejecutar.assert_awaited_once_with(group="CBBE", preset="Curvas", build_morphs=False)
    assert hilos["runner"] != hilo_del_loop
    assert hilos["destino"] != hilo_del_loop
    assert next(iter(respuesta)) == "estado_contrato"
    assert respuesta["estado_contrato"] == EstadoBodySlide.SUCCESS.value


async def test_la_corrida_sin_preset_deja_que_el_servicio_lo_resuelva() -> None:
    cableado, _ = _cableado_espia()
    servicio = MagicMock()
    servicio.ejecutar = AsyncMock(
        return_value=ResultadoDelServicio(estado=EstadoBodySlide.SUCCESS, payload={"success": True, "message": ""})
    )
    with patch("sky_claw.local.tools.bodyslide_service.BodySlidePipelineService", return_value=servicio):
        await RunBodySlideStrategy(cableado=cableado, lock_manager=None, snapshot_manager=None).execute(
            {"group": "CBBE", "preset": ""}
        )
    servicio.ejecutar.assert_awaited_once_with(group="CBBE", preset=None, build_morphs=True)


# ---------------------------------------------------------------------------
# El gate HITL: solo la corrida
# ---------------------------------------------------------------------------


def _cadena(dispatcher: Any, nombre: str) -> list[Any]:
    return list(dispatcher._middleware[nombre])


@pytest.mark.parametrize(
    ("nombre", "con_gate"),
    [("leer_eleccion_bodyslide", False), ("guardar_preset_bodyslide", False), ("run_bodyslide", True)],
)
def test_solo_la_corrida_pasa_por_el_gate_hitl(nombre: str, con_gate: bool) -> None:
    dispatcher = build_orchestration_dispatcher(crear_dependencias_dispatcher())
    assert any(isinstance(m, HitlGateMiddleware) for m in _cadena(dispatcher, nombre)) is con_gate


def test_el_dispatcher_entrega_el_cableado_de_las_dependencias() -> None:
    import dataclasses

    cableado, _ = _cableado_espia()
    deps = dataclasses.replace(crear_dependencias_dispatcher(), bodyslide_cableado=cableado)
    dispatcher = build_orchestration_dispatcher(deps)
    for nombre in ("leer_eleccion_bodyslide", "guardar_preset_bodyslide", "run_bodyslide"):
        assert dispatcher._strategies[nombre]._cableado is cableado


# ---------------------------------------------------------------------------
# Review CodeRabbit #1122: el cartel de aprobación y las salidas legacy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("barrera", "payload", "esperado", "prohibido"),
    [
        # Barrera baja (producción hoy): sin ``-p``, BodySlide construye con SU ``SelectedPreset``.
        (False, {"group": "CBBE"}, "SelectedPreset", "guardó"),
        (False, {"group": "CBBE", "preset": ""}, "SelectedPreset", "guardó"),
        # Barrera alta: el servicio resuelve el preset que guardó el operador.
        (True, {"group": "CBBE"}, "guardó", "SelectedPreset"),
        # Preset explícito: se nombra tal cual, con cualquier barrera.
        (False, {"group": "CBBE", "preset": "Curvas"}, "'Curvas'", "SelectedPreset"),
        (True, {"group": "CBBE", "preset": "Curvas"}, "'Curvas'", "guardó"),
    ],
    ids=["baja-sin", "baja-vacio", "alta-sin", "baja-explicito", "alta-explicito"],
)
def test_el_cartel_de_aprobacion_nombra_el_preset_que_se_va_a_construir(
    barrera: bool, payload: dict[str, Any], esperado: str, prohibido: str
) -> None:
    estrategia = RunBodySlideStrategy(cableado=None, lock_manager=None, snapshot_manager=None)
    with patch("sky_claw.local.tools.bodyslide_service._CONTENCION_BODYSLIDE_VERIFICADA", barrera):
        texto = estrategia.describe_for_approval(payload)
    assert esperado in texto
    assert prohibido not in texto


@pytest.mark.parametrize(
    ("runner", "lock_manager", "estado"),
    [
        (None, "lm", EstadoBodySlide.RUNNER_NOT_CONFIGURED),
        (
            SimpleNamespace(config=SimpleNamespace(bodyslide_exe=None, game_path=None)),
            None,
            EstadoBodySlide.PROTECTION_MISSING,
        ),
    ],
    ids=["sin-runner", "sin-proteccion"],
)
async def test_las_salidas_legacy_del_servicio_llegan_con_success_y_message(
    runner: Any, lock_manager: Any, estado: EstadoBodySlide
) -> None:
    # Arrange: el servicio REAL, con sus ramas legacy ``{"error": ...}`` (sin ``success``).
    cableado = CableadoDeBodySlide(runner=lambda: runner, destino=lambda: None, presets=None, config_path=None)
    estrategia = RunBodySlideStrategy(cableado=cableado, lock_manager=lock_manager, snapshot_manager="sm")
    # Act
    respuesta = await estrategia.execute({"group": "CBBE"})
    # Assert: contrato ``success``/``message`` de AGENTS.md, el veredicto primero y la clave legacy intacta.
    assert next(iter(respuesta)) == "estado_contrato"
    assert respuesta["estado_contrato"] == estado.value
    assert respuesta["success"] is False
    assert respuesta["message"] == respuesta["error"]
    assert respuesta["message"]
