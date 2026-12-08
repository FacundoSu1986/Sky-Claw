"""BodySlide PR 4a — el preset lo elige el operador, una vez por grupo (D-H, D-I).

Brief: ``docs/design/specs/2026-12-06-bodyslide-pr4-brief.md`` §3 y §4.

Propiedades del mecanismo:

- *Guardar el preset de un grupo nunca borra el de otro grupo.* El merge-on-save de ``Config.save()``
  compara por clave de primer nivel: un mapa viejo en memoria pisaría las entradas que otra superficie
  guardó. Por eso hay UNA sola función de guardado por grupo, que relee el disco bajo el lock de
  escritura y cambia solo esa entrada; y un censo por AST congela quién conoce el nombre del campo.
- *Los argumentos del agente no cuentan como confirmación del operador.* La tool de guardado pide
  aprobación explícita con el grupo y el preset exactos; sin aprobación no escribe nada.
"""

from __future__ import annotations

import ast
import asyncio
import json
import pathlib
import tomllib
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.security.hitl import Decision
from sky_claw.config import Config
from sky_claw.local.local_config import escribir_campo, guardar_config
from sky_claw.local.tools.bodyslide_presets import (
    CAMPO_DE_PRESETS,
    PresetNoGuardableError,
    PresetsIlegiblesError,
    guardar_preset_de_grupo,
    guardar_preset_de_grupo_bloqueante,
    leer_presets,
    presets_de,
)

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
_TOML_DE_USUARIO = 'mo2_root = "D:/Modding/MO2"\nbodyslide_exe = "D:/Tools/BodySlide x64.exe"\n'


@pytest.fixture
def config_path(tmp_path: pathlib.Path) -> pathlib.Path:
    ruta = tmp_path / "config.toml"
    ruta.write_text(_TOML_DE_USUARIO, encoding="utf-8")
    return ruta


def _en_disco(ruta: pathlib.Path) -> dict[str, Any]:
    return tomllib.loads(ruta.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Campo de config
# ---------------------------------------------------------------------------


def test_el_campo_nace_vacio_en_los_defaults(tmp_path: pathlib.Path) -> None:
    """Sin elección guardada el mapa está vacío, nunca ausente: ``Config.__getattr__`` solo lee ``_data``."""
    cfg = Config(tmp_path / "config.toml")
    assert CAMPO_DE_PRESETS == "bodyslide_presets"
    assert cfg.bodyslide_presets == {}
    assert presets_de(cfg) == {}


def test_guardar_persiste_y_sobrevive_al_reinicio(config_path: pathlib.Path) -> None:
    # Act
    guardar_preset_de_grupo(config_path, "CBBE", "Zeroed Sliders")
    # Assert: objeto nuevo, misma ruta, y lo del usuario sigue ahí.
    reiniciado = Config(config_path)
    assert reiniciado.bodyslide_presets == {"CBBE": "Zeroed Sliders"}
    assert reiniciado.mo2_root == "D:/Modding/MO2"
    assert leer_presets(config_path) == {"CBBE": "Zeroed Sliders"}


def test_guardar_otro_preset_del_mismo_grupo_lo_reemplaza(config_path: pathlib.Path) -> None:
    guardar_preset_de_grupo(config_path, "CBBE", "Zeroed Sliders")
    guardar_preset_de_grupo(config_path, "CBBE", "Curvas")
    assert leer_presets(config_path) == {"CBBE": "Curvas"}


@pytest.mark.parametrize(
    "preset",
    ["Curvy (CBBE)", " Curvas", "Curvas ", "presets/Curvas", "Curvas.xml", "C:Curvas", "a?b", ""],
    ids=["parentesis", "espacio-inicial", "espacio-final", "ruta", "xml", "dos-puntos", "pregunta", "vacio"],
)
def test_un_nombre_que_el_runner_rechaza_no_se_guarda(config_path: pathlib.Path, preset: str) -> None:
    """D-J: un nombre que ``_validar_preset`` rechaza nunca podría llegar a ``-p``: no se guarda."""
    antes = config_path.read_bytes()
    with pytest.raises(PresetNoGuardableError):
        guardar_preset_de_grupo(config_path, "CBBE", preset)
    assert config_path.read_bytes() == antes


@pytest.mark.parametrize("grupo", ["CBBE.", "", "a/b", "CON"], ids=["punto-final", "vacio", "ruta", "reservado"])
def test_un_grupo_invalido_no_se_guarda(config_path: pathlib.Path, grupo: str) -> None:
    antes = config_path.read_bytes()
    with pytest.raises(PresetNoGuardableError):
        guardar_preset_de_grupo(config_path, grupo, "Curvas")
    assert config_path.read_bytes() == antes


@pytest.mark.parametrize(
    "valor",
    ['bodyslide_presets = "CBBE"\n', "bodyslide_presets = [1, 2]\n", "[bodyslide_presets]\nCBBE = 3\n"],
    ids=["texto", "lista", "valor-no-texto"],
)
def test_un_mapa_ilegible_falla_cerrado(tmp_path: pathlib.Path, valor: str) -> None:
    """Un mapa que no es ``{texto: texto}`` no se interpreta: ni se lee como vacío ni se sobrescribe."""
    ruta = tmp_path / "config.toml"
    ruta.write_text(valor, encoding="utf-8")
    with pytest.raises(PresetsIlegiblesError):
        leer_presets(ruta)
    antes = ruta.read_bytes()
    with pytest.raises(PresetsIlegiblesError):
        guardar_preset_de_grupo(ruta, "CBBE", "Curvas")
    assert ruta.read_bytes() == antes


def test_sin_archivo_no_hay_presets(tmp_path: pathlib.Path) -> None:
    assert leer_presets(tmp_path / "no-existe.toml") == {}


# ---------------------------------------------------------------------------
# Carrera: guardar un grupo nunca borra otro
# ---------------------------------------------------------------------------


async def test_una_superficie_con_el_mapa_viejo_no_borra_el_grupo_que_guardo_la_otra(
    config_path: pathlib.Path,
) -> None:
    """El caso del brief: una instancia guarda G2, otra con el mapa viejo guarda G1, y las dos sobreviven."""
    # Arrange: el agente construye su Config cuando el mapa todavía está vacío.
    cfg_del_agente = Config(config_path)
    assert cfg_del_agente.bodyslide_presets == {}
    # Act: la GUI guarda UNP; después el agente guarda CBBE por la función de guardado.
    await guardar_preset_de_grupo_bloqueante(config_path, "UNP", "Curvas")
    await guardar_preset_de_grupo_bloqueante(config_path, "CBBE", "Zeroed Sliders")
    # Y el objeto viejo del agente salva otro campo: no puede resucitar su mapa vacío.
    escribir_campo(cfg_del_agente, "loot_exe", "D:/Tools/LOOT/LOOT.exe")
    guardar_config(cfg_del_agente, config_path)
    # Assert
    en_disco = _en_disco(config_path)
    assert en_disco["bodyslide_presets"] == {"UNP": "Curvas", "CBBE": "Zeroed Sliders"}
    assert en_disco["loot_exe"] == "D:/Tools/LOOT/LOOT.exe"


async def test_dos_guardados_concurrentes_conservan_las_dos_entradas(config_path: pathlib.Path) -> None:
    await asyncio.gather(
        guardar_preset_de_grupo_bloqueante(config_path, "CBBE", "Zeroed Sliders"),
        guardar_preset_de_grupo_bloqueante(config_path, "UNP", "Curvas"),
        guardar_preset_de_grupo_bloqueante(config_path, "3BA", "Delgada"),
    )
    assert leer_presets(config_path) == {"CBBE": "Zeroed Sliders", "UNP": "Curvas", "3BA": "Delgada"}


def test_reasignar_el_mapa_viejo_en_memoria_si_borraria_el_otro_grupo(config_path: pathlib.Path) -> None:
    """Control del mecanismo: el defecto existe si alguien escribe el campo por fuera de la función.

    Por eso el censo de abajo congela quién conoce el nombre del campo.
    """
    viejo = Config(config_path)
    guardar_preset_de_grupo(config_path, "UNP", "Curvas")
    escribir_campo(viejo, CAMPO_DE_PRESETS, {**viejo.bodyslide_presets, "CBBE": "Zeroed Sliders"})
    guardar_config(viejo, config_path)
    assert _en_disco(config_path)["bodyslide_presets"] == {"CBBE": "Zeroed Sliders"}


def _modulos_que_nombran(literal: str) -> set[str]:
    encontrados: set[str] = set()
    for archivo in sorted((_RAIZ / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        if any(isinstance(n, ast.Constant) and n.value == literal for n in ast.walk(arbol)):
            encontrados.add(archivo.relative_to(_RAIZ).as_posix())
    return encontrados


def _importadores_de(modulo: str) -> set[str]:
    encontrados: set[str] = set()
    for archivo in sorted((_RAIZ / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if (
                isinstance(nodo, ast.ImportFrom)
                and nodo.module
                and nodo.module.endswith(modulo)
                or isinstance(nodo, ast.Import)
                and any(a.name.endswith(modulo) for a in nodo.names)
            ):
                encontrados.add(archivo.relative_to(_RAIZ).as_posix())
    return encontrados


def test_solo_la_funcion_de_guardado_conoce_el_nombre_del_campo() -> None:
    """Censo por igualdad: el campo se nombra en los defaults, en su módulo y en el lector JSON legacy.

    Un escritor nuevo que reasigne el mapa desde su propia instancia de ``Config`` rompe este ancla
    hasta que pasa por ``guardar_preset_de_grupo``. ``local_config.py`` solo LEE el campo en ``load()``:
    sin esa lectura, el formato JSON perdía los grupos guardados (review CodeRabbit #1118).
    """
    assert _modulos_que_nombran("bodyslide_presets") == {
        "sky_claw/config.py",
        "sky_claw/local/local_config.py",
        "sky_claw/local/tools/bodyslide_presets.py",
    }


def test_quienes_usan_los_presets_guardados_estan_congelados() -> None:
    """La lectura llega al servicio inyectada; el guardado, solo por la tool del agente y la de la GUI (4b2a).

    Las dos guardan con la MISMA ``guardar_preset_de_grupo_bloqueante``.
    """
    assert _importadores_de("bodyslide_presets") == {
        "sky_claw/app/agent/tools/__init__.py",
        "sky_claw/app/agent/tools/bodyslide_tools.py",
        "sky_claw/app/orchestrator/tool_strategies/bodyslide.py",
        "sky_claw/local/tools/bodyslide_service.py",
    }


# ---------------------------------------------------------------------------
# Tool del agente: guardar exige la aprobación del operador
# ---------------------------------------------------------------------------


def _hitl(decision: Decision) -> MagicMock:
    hitl = MagicMock()
    hitl.request_approval = AsyncMock(return_value=decision)
    return hitl


async def test_con_aprobacion_guarda_el_par_exacto_que_se_mostro(config_path: pathlib.Path) -> None:
    from sky_claw.app.agent.tools.bodyslide_tools import guardar_preset_bodyslide

    # Arrange
    hitl = _hitl(Decision.APPROVED)
    # Act
    respuesta = json.loads(await guardar_preset_bodyslide(hitl, config_path, group="CBBE", preset="Zeroed Sliders"))
    # Assert: contrato success/message y el par guardado.
    assert respuesta["success"] is True
    assert respuesta["message"] == ""
    assert leer_presets(config_path) == {"CBBE": "Zeroed Sliders"}
    # El operador vio el grupo y el preset exactos.
    hitl.request_approval.assert_awaited_once()
    kwargs = hitl.request_approval.await_args.kwargs
    assert "'CBBE'" in kwargs["reason"]
    assert "'Zeroed Sliders'" in kwargs["reason"]
    assert kwargs["category"] == "tool_execution"


@pytest.mark.parametrize("decision", [Decision.DENIED, Decision.TIMEOUT])
async def test_sin_aprobacion_no_escribe_nada(config_path: pathlib.Path, decision: Decision) -> None:
    from sky_claw.app.agent.tools.bodyslide_tools import guardar_preset_bodyslide

    antes = config_path.read_bytes()
    respuesta = json.loads(await guardar_preset_bodyslide(_hitl(decision), config_path, group="CBBE", preset="Curvas"))
    assert respuesta["success"] is False
    assert decision.value in respuesta["message"]
    assert config_path.read_bytes() == antes


async def test_sin_canal_de_aprobacion_no_escribe_nada(config_path: pathlib.Path) -> None:
    from sky_claw.app.agent.tools.bodyslide_tools import guardar_preset_bodyslide

    antes = config_path.read_bytes()
    respuesta = json.loads(await guardar_preset_bodyslide(None, config_path, group="CBBE", preset="Curvas"))
    assert respuesta["success"] is False
    assert respuesta["message"]
    assert config_path.read_bytes() == antes


async def test_sin_ruta_de_config_no_pide_aprobacion(tmp_path: pathlib.Path) -> None:
    from sky_claw.app.agent.tools.bodyslide_tools import guardar_preset_bodyslide

    hitl = _hitl(Decision.APPROVED)
    respuesta = json.loads(await guardar_preset_bodyslide(hitl, None, group="CBBE", preset="Curvas"))
    assert respuesta["success"] is False
    hitl.request_approval.assert_not_awaited()


async def test_un_nombre_invalido_no_llega_a_pedir_aprobacion(config_path: pathlib.Path) -> None:
    """Validar antes de preguntar: el operador nunca aprueba algo que igual no se podría guardar."""
    from sky_claw.app.agent.tools.bodyslide_tools import guardar_preset_bodyslide

    hitl = _hitl(Decision.APPROVED)
    antes = config_path.read_bytes()
    respuesta = json.loads(await guardar_preset_bodyslide(hitl, config_path, group="CBBE", preset="Curvy (CBBE)"))
    assert respuesta["success"] is False
    hitl.request_approval.assert_not_awaited()
    assert config_path.read_bytes() == antes


def test_el_registry_expone_la_tool_de_guardado_con_su_schema(tmp_path: pathlib.Path) -> None:
    from sky_claw.app.agent.tools import AsyncToolRegistry

    reg = AsyncToolRegistry(registry=MagicMock(), mo2=MagicMock(), sync_engine=MagicMock(), loot_exe=None)
    herramienta = reg.tools["save_bodyslide_preset"]
    assert set(herramienta.input_schema["properties"]) == {"group", "preset"}
    assert "operator" in herramienta.description


async def test_el_registry_guarda_con_su_hitl_y_su_ruta(tmp_path: pathlib.Path) -> None:
    from sky_claw.app.agent.tools import AsyncToolRegistry

    # Arrange
    ruta = tmp_path / "config.toml"
    ruta.write_text(_TOML_DE_USUARIO, encoding="utf-8")
    hitl = _hitl(Decision.APPROVED)
    reg = AsyncToolRegistry(
        registry=MagicMock(), mo2=MagicMock(), sync_engine=MagicMock(), loot_exe=None, hitl=hitl, config_path=ruta
    )
    # Act
    respuesta = json.loads(await reg.execute("save_bodyslide_preset", {"group": "CBBE", "preset": "Curvas"}))
    # Assert
    assert respuesta["success"] is True
    assert leer_presets(ruta) == {"CBBE": "Curvas"}


def test_el_registry_lee_los_presets_de_su_ruta_en_cada_corrida(tmp_path: pathlib.Path) -> None:
    from sky_claw.app.agent.tools import AsyncToolRegistry

    ruta = tmp_path / "config.toml"
    ruta.write_text(_TOML_DE_USUARIO, encoding="utf-8")
    reg = AsyncToolRegistry(
        registry=MagicMock(), mo2=MagicMock(), sync_engine=MagicMock(), loot_exe=None, config_path=ruta
    )
    lector = reg._lector_de_presets_bodyslide()
    assert lector is not None
    assert lector() == {}
    guardar_preset_de_grupo(ruta, "CBBE", "Curvas")
    assert lector() == {"CBBE": "Curvas"}

    sin_ruta = AsyncToolRegistry(registry=MagicMock(), mo2=MagicMock(), sync_engine=MagicMock(), loot_exe=None)
    assert sin_ruta._lector_de_presets_bodyslide() is None


def test_la_descripcion_del_preset_ya_no_elige_por_el_operador() -> None:
    """4a saca «último usado» y la instrucción de usar ``Zeroed Sliders`` por su cuenta."""
    from sky_claw.app.agent.tools.schemas import BodySlideBatchParams

    descripcion = BodySlideBatchParams.model_fields["preset"].description or ""
    assert "Zeroed Sliders" not in descripcion
    assert "last used" not in descripcion
    assert "ask the operator" in descripcion
    assert "save_bodyslide_preset" in descripcion


# ---------------------------------------------------------------------------
# Review CodeRabbit #1118: config JSON legacy y cancelación del guardado
# ---------------------------------------------------------------------------


def test_todo_campo_de_local_config_sobrevive_guardar_y_recargar(tmp_path: pathlib.Path) -> None:
    """El formato JSON legacy relee cada campo que escribe: si ``load()`` omite uno, el próximo guardado
    parte de un default y lo pierde. Enumera los campos de la dataclass en vez de muestrear uno."""
    import dataclasses

    from sky_claw.local.local_config import LocalConfig, load, save

    # Arrange: un valor no-default por campo, según su tipo declarado.
    valores: dict[str, Any] = {}
    for campo in dataclasses.fields(LocalConfig):
        tipo = str(campo.type)
        if "bool" in tipo:
            valores[campo.name] = not campo.default
        elif "dict" in tipo:
            valores[campo.name] = {"CBBE": "Curvas"}
        elif "list" in tipo:
            valores[campo.name] = ["Un mod"]
        else:
            valores[campo.name] = f"valor-{campo.name}"
    ruta = tmp_path / "sky_claw_config.json"
    # Act
    save(LocalConfig(**valores), ruta)
    recargado = load(ruta)
    # Assert
    perdidos = {nombre for nombre, valor in valores.items() if getattr(recargado, nombre) != valor}
    assert perdidos == set()


def test_con_config_json_guardar_otro_grupo_conserva_el_anterior(tmp_path: pathlib.Path) -> None:
    ruta = tmp_path / "sky_claw_config.json"
    ruta.write_text(json.dumps({"mo2_root": "D:/Modding/MO2"}), encoding="utf-8")
    guardar_preset_de_grupo(ruta, "CBBE", "Zeroed Sliders")
    guardar_preset_de_grupo(ruta, "UNP", "Curvas")
    assert leer_presets(ruta) == {"CBBE": "Zeroed Sliders", "UNP": "Curvas"}


async def test_cancelar_un_guardado_sostiene_el_lock_hasta_que_termina_el_hilo(
    config_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un hilo no se cancela: si el lock se suelta al cancelar al llamador, otro guardado relee el mapa
    viejo mientras el primero todavía escribe, y el último en escribir borra el grupo del otro."""
    import threading

    from sky_claw.local import local_config
    from sky_claw.local.tools import bodyslide_presets

    arranco = threading.Event()
    liberar = threading.Event()
    guardar_real = bodyslide_presets.guardar_preset_de_grupo

    def guardar_lento(path: pathlib.Path, grupo: str, preset: str) -> None:
        arranco.set()
        liberar.wait(timeout=10)
        guardar_real(path, grupo, preset)

    monkeypatch.setattr(bodyslide_presets, "guardar_preset_de_grupo", guardar_lento)
    lock = local_config._obtener_lock_de_escritura()
    # Arrange: el guardado queda en vuelo dentro del hilo.
    tarea = asyncio.ensure_future(guardar_preset_de_grupo_bloqueante(config_path, "CBBE", "Zeroed Sliders"))
    while not arranco.is_set():
        await asyncio.sleep(0.01)
    # Act: cancelan al llamador mientras el hilo sigue escribiendo.
    tarea.cancel()
    await asyncio.sleep(0.05)
    # Assert: el lock sigue tomado hasta que el hilo termina; recién ahí se propaga la cancelación.
    assert lock.locked()
    liberar.set()
    with pytest.raises(asyncio.CancelledError):
        await tarea
    assert not lock.locked()
    assert leer_presets(config_path) == {"CBBE": "Zeroed Sliders"}


def test_los_textos_del_agente_no_prometen_el_preset_guardado_con_la_barrera_baja() -> None:
    """Con ``_CONTENCION_BODYSLIDE_VERIFICADA = False`` el camino legacy no lee la elección guardada: ni la
    descripción del preset, ni la de la tool de guardado, ni lo que ve el operador al aprobar pueden
    decir lo contrario."""
    import inspect

    from sky_claw.app.agent.tools import AsyncToolRegistry, bodyslide_tools
    from sky_claw.app.agent.tools.schemas import BodySlideBatchParams

    descripcion_preset = BodySlideBatchParams.model_fields["preset"].description or ""
    registry = AsyncToolRegistry(registry=MagicMock(), mo2=MagicMock(), sync_engine=MagicMock(), loot_exe=None)
    descripcion_tool = registry.tools["save_bodyslide_preset"].description
    fuente_de_la_tool = inspect.getsource(bodyslide_tools.guardar_preset_bodyslide)

    for texto in (descripcion_preset, descripcion_tool):
        assert "containment" in texto
    assert "Las próximas corridas del grupo usan este preset" not in fuente_de_la_tool
    assert "contención" in fuente_de_la_tool
