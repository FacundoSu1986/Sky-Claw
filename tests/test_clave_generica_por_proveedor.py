"""La clave genérica ``llm_api_key`` pertenece al proveedor guardado y nunca se usa para otro.

Ajustes y el asistente gráfico guardan la clave dos veces: en ``{proveedor}_api_key`` y en la genérica, que no
dice de quién es. Al pasar a un proveedor sin clave propia, el arranque tomaba la genérica y le mandaba a OpenAI,
por ejemplo, la clave de Anthropic; con la bóveda activa, además, quedaba sembrada como si fuera de OpenAI.

La propiedad: *toda superficie que elige proveedor exige su clave, y la genérica solo cuenta si el proveedor no
cambia*. El ancla del final enumera por AST quién nombra ``llm_api_key``.
"""

from __future__ import annotations

import ast
import asyncio
import importlib.util
import pathlib
import sys
from collections.abc import Callable
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import keyring
import pytest

from sky_claw.app.agent.providers import ProviderConfigError
from sky_claw.app.comms.frontend_bridge import PROVIDER_KEY_MAP
from sky_claw.app_context import resolver_api_key_de_arranque
from sky_claw.config import Config, clave_generica_es_de

RAIZ = pathlib.Path(__file__).resolve().parent.parent
NUBE = sorted(PROVIDER_KEY_MAP)
CAMBIOS = [(viejo, nuevo) for viejo in [*NUBE, "ollama", "antropic", ""] for nuevo in NUBE if viejo != nuevo]


@pytest.fixture()
def claves(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Keyring en memoria."""
    guardadas: dict[str, str] = {}
    monkeypatch.setattr(keyring, "get_password", lambda _servicio, clave: guardadas.get(clave))
    monkeypatch.setattr(keyring, "set_password", lambda _servicio, clave, valor: guardadas.update({clave: valor}))
    monkeypatch.setattr(keyring, "delete_password", lambda _servicio, clave: guardadas.pop(clave, None))
    return guardadas


# --- La regla -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("proveedor", "guardado", "esperado"),
    [
        ("openai", "openai", True),
        (" OpenAI ", "openai", True),
        ("openai", " OpenAI ", True),
        ("openai", "anthropic", False),
        ("openai", "", False),
        ("openai", None, False),
        ("", "", False),
        ("1", 1, False),
    ],
)
def test_la_generica_solo_es_del_proveedor_guardado(proveedor: str, guardado: object, esperado: bool) -> None:
    assert clave_generica_es_de(proveedor, guardado) is esperado


# --- Arranque (incluye ``--provider``) ------------------------------------------------


@pytest.mark.parametrize(("viejo", "nuevo"), CAMBIOS)
def test_el_arranque_no_usa_la_generica_de_otro_proveedor(
    viejo: str, nuevo: str, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = SimpleNamespace(llm_provider=viejo, llm_api_key="clave-ajena", **{f"{nuevo}_api_key": ""})
    with pytest.raises(ProviderConfigError) as error:
        resolver_api_key_de_arranque(cfg, nuevo)
    assert "clave-ajena" not in str(error.value) + caplog.text


@pytest.mark.parametrize("proveedor", NUBE)
def test_el_arranque_conserva_la_generica_del_proveedor_guardado(proveedor: str) -> None:
    cfg = SimpleNamespace(llm_provider=proveedor, llm_api_key="generica", **{f"{proveedor}_api_key": ""})
    assert resolver_api_key_de_arranque(cfg, proveedor) == "generica"


@pytest.mark.parametrize("proveedor", NUBE)
def test_la_clave_propia_alcanza_aunque_se_cambie_de_proveedor(proveedor: str) -> None:
    cfg = SimpleNamespace(llm_provider="ollama", llm_api_key="clave-ajena", **{f"{proveedor}_api_key": "propia"})
    assert resolver_api_key_de_arranque(cfg, proveedor) == "propia"


# --- Asistente de consola --------------------------------------------------------------


def _cargar_first_run() -> ModuleType:
    ruta = RAIZ / "local_scripts" / "scripts" / "first_run.py"
    spec = importlib.util.spec_from_file_location("first_run_claves", ruta)
    assert spec is not None and spec.loader is not None
    modulo = importlib.util.module_from_spec(spec)
    snapshot = list(sys.path)
    try:
        spec.loader.exec_module(modulo)
    finally:
        sys.path[:] = snapshot
    return modulo


async def _correr_asistente(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, *, guardado: str, elegido: str, intentos: list[str]
) -> tuple[list[str], Config]:
    """Devuelve las preguntas por la clave del LLM y la config que lee el arranque siguiente."""
    ruta = tmp_path / "config.toml"
    ruta.write_text(f'llm_provider = "{guardado}"\n', encoding="utf-8")
    (tmp_path / "ModOrganizer.exe").touch()
    first_run = _cargar_first_run()
    rutas = {"mo2_root": str(tmp_path), "skyrim_path": str(tmp_path)}
    monkeypatch.setattr(first_run, "Config", lambda: Config(ruta))
    monkeypatch.setattr(first_run.AutoDetector, "detect_all", AsyncMock(return_value=rutas))
    monkeypatch.setattr("builtins.input", lambda p: elegido if p.startswith("Proveedor") else "")
    pendientes = iter(intentos)
    preguntas: list[str] = []

    def _leer_clave(pregunta: str) -> str:
        if not pregunta.startswith("API Key para"):
            return ""
        preguntas.append(pregunta)
        return next(pendientes)

    monkeypatch.setattr(first_run.getpass, "getpass", _leer_clave)
    await first_run.first_run_wizard()
    return preguntas, Config(ruta)


@pytest.mark.parametrize(("viejo", "nuevo"), CAMBIOS)
async def test_el_asistente_repregunta_la_clave_al_cambiar_de_proveedor(
    viejo: str,
    nuevo: str,
    claves: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    claves["llm_api_key"] = "clave-ajena"
    preguntas, cfg = await _correr_asistente(
        monkeypatch, tmp_path, guardado=viejo, elegido=nuevo, intentos=["", "   ", "propia"]
    )
    assert len(preguntas) == 3
    assert all("jena" not in pregunta for pregunta in preguntas), "no sugiere la clave de otro proveedor"
    assert "Falta la API key" in capsys.readouterr().out
    assert resolver_api_key_de_arranque(cfg, nuevo) == "propia"


@pytest.mark.parametrize("proveedor", NUBE)
async def test_el_asistente_no_termina_sin_clave(
    proveedor: str, claves: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """Decía «Ya podes iniciar Sky-Claw!» y el chat no respondía."""
    preguntas, _cfg = await _correr_asistente(
        monkeypatch, tmp_path, guardado=proveedor, elegido="", intentos=["", "propia"]
    )
    assert len(preguntas) == 2
    assert claves[f"{proveedor}_api_key"] == "propia"


@pytest.mark.parametrize("proveedor", NUBE)
async def test_enter_conserva_la_generica_del_mismo_proveedor(
    proveedor: str, claves: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """Instalación vieja con una sola clave: Enter la acepta y pasa a ser la del proveedor."""
    claves["llm_api_key"] = "sk-heredada"
    preguntas, _cfg = await _correr_asistente(monkeypatch, tmp_path, guardado=proveedor, elegido="", intentos=[""])
    assert "****dada" in preguntas[0]
    assert claves[f"{proveedor}_api_key"] == "sk-heredada"


# --- Puente web ------------------------------------------------------------------------


def _puente(guardado: str) -> tuple[Any, MagicMock, AsyncMock]:
    from sky_claw.app.comms.frontend_bridge import FrontendBridge

    config = MagicMock(llm_provider=guardado, _data={"llm_provider": guardado})
    contexto = MagicMock(reload_llm_provider=AsyncMock(return_value=True))
    puente = FrontendBridge(router=MagicMock(), session=MagicMock(), config=config, app_context=contexto)
    resultado = AsyncMock()
    puente._send_config_result = resultado  # type: ignore[method-assign]
    return puente, config, resultado


@pytest.mark.parametrize(("viejo", "nuevo"), CAMBIOS)
async def test_el_puente_rechaza_el_cambio_sin_clave_propia(viejo: str, nuevo: str, claves: dict[str, str]) -> None:
    claves["llm_api_key"] = "clave-ajena"
    puente, config, resultado = _puente(viejo)

    await puente._handle_update_config({"id": "m", "content": {"llm_provider": nuevo}})

    assert resultado.await_args.args[1] is False
    assert nuevo in resultado.await_args.args[2]
    assert config._data == {"llm_provider": viejo}
    config.save.assert_not_called()
    puente.ctx.reload_llm_provider.assert_not_awaited()


@pytest.mark.parametrize(
    ("viejo", "guardadas", "contenido"),
    [
        ("anthropic", {"openai_api_key": "propia"}, {"llm_provider": "openai"}),
        ("openai", {"llm_api_key": "generica"}, {"llm_provider": "openai"}),
        ("anthropic", {}, {"llm_provider": "openai", "llm_api_key": "nueva"}),
        ("anthropic", {}, {"llm_provider": "ollama"}),
        ("anthropic", {}, {"telegram_chat_id": "123"}),
    ],
    ids=["clave-propia", "mismo-proveedor", "clave-tipeada", "ollama", "sin-cambio"],
)
async def test_el_puente_acepta_los_cambios_legitimos(
    viejo: str, guardadas: dict[str, str], contenido: dict[str, str], claves: dict[str, str]
) -> None:
    claves.update(guardadas)
    puente, config, resultado = _puente(viejo)
    await puente._handle_update_config({"id": "m", "content": contenido})
    assert resultado.await_args.args[1] is True
    config.save.assert_called_once()


# --- Perfil aislado: las claves están en el config.toml y el keyring falla siempre ------------


def _guardar_por_ajustes(config: Config, contenido: dict[str, str]) -> bool:
    from sky_claw.app.gui.sky_claw_gui import save_settings

    return save_settings(config._config_path, contenido) is None


def _guardar_por_el_puente(config: Config, contenido: dict[str, str]) -> bool:
    from sky_claw.app.comms.frontend_bridge import FrontendBridge

    contexto = MagicMock(reload_llm_provider=AsyncMock(return_value=False))
    puente = FrontendBridge(router=MagicMock(), session=MagicMock(), config=config, app_context=contexto)
    resultado = AsyncMock()
    puente._send_config_result = resultado  # type: ignore[method-assign]
    asyncio.run(puente._handle_update_config({"id": "m", "content": contenido}))
    return bool(resultado.await_args.args[1])


@pytest.mark.parametrize("guardar", [_guardar_por_ajustes, _guardar_por_el_puente])
@pytest.mark.parametrize(
    ("aislado", "claves_toml", "nuevo", "se_guarda"),
    [
        ("1", {"deepseek_api_key": "propia"}, "deepseek", True),
        ("1", {"openai_api_key": "propia"}, "openai", True),
        ("1", {"llm_api_key": "generica"}, "deepseek", True),
        ("1", {"llm_api_key": "ajena"}, "openai", False),
        ("1", {}, "deepseek", False),
        # Sin aislar manda el llavero: la recarga lee de ahí y con la propia ilegible tomaría la genérica ajena.
        ("0", {"openai_api_key": "propia"}, "openai", False),
    ],
    ids=["mismo-con-propia", "cambio-con-propia", "mismo-con-generica", "generica-ajena", "sin-clave", "sin-aislar"],
)
def test_el_perfil_aislado_guarda_con_la_clave_del_toml(
    guardar: Callable[[Config, dict[str, str]], bool],
    aislado: str,
    claves_toml: dict[str, str],
    nuevo: str,
    se_guarda: bool,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def sin_llavero(*_args: object) -> None:
        raise keyring.errors.NoKeyringError("sin backend")

    monkeypatch.setenv("SKYCLAW_ISOLATED", aislado)
    monkeypatch.setattr(keyring, "set_keyring", lambda _backend: None)  # el aislamiento lo cambia para todo el proceso
    monkeypatch.setattr(keyring, "get_password", sin_llavero)
    monkeypatch.setattr(keyring, "set_password", sin_llavero)
    ruta = tmp_path / "config.toml"
    lineas = {"llm_provider": "deepseek", "telegram_chat_id": "1", **claves_toml}
    ruta.write_text("".join(f'{clave} = "{valor}"\n' for clave, valor in lineas.items()), encoding="utf-8")
    antes = ruta.read_bytes()

    assert guardar(Config(ruta), {"llm_provider": nuevo, "telegram_chat_id": "123"}) is se_guarda

    if se_guarda:
        guardado = Config(ruta)
        assert (guardado.llm_provider, guardado.telegram_chat_id) == (nuevo, "123")
        assert {clave: getattr(guardado, clave) for clave in claves_toml} == claves_toml
    else:
        assert ruta.read_bytes() == antes


# --- Ancla -----------------------------------------------------------------------------

#: Quién nombra la clave genérica y por qué no puede mandarla a otro proveedor. Uno nuevo rompe el ancla: antes de
#: sumarlo, comprobar que respeta ``clave_generica_es_de``.
QUIENES_NOMBRAN_LA_GENERICA = {
    ("local_scripts/scripts/first_run.py", "_pedir_clave_llm"): "aplica la regla",
    ("sky_claw/config.py", "hay_clave_en_perfil_aislado"): "aplica la regla",
    ("sky_claw/app_context.py", "resolver_api_key_de_arranque"): "aplica la regla",
    ("sky_claw/app/comms/frontend_bridge.py", "_handle_update_config"): "aplica la regla antes de guardar",
    ("sky_claw/app/gui/sky_claw_gui.py", "save_settings"): "aplica la regla antes de guardar",
    ("sky_claw/app/gui/setup_wizard.py", "_validate_and_save"): "exige la clave siempre",
    ("sky_claw/app_context.py", "reload_llm_provider"): "corre después de guardar por Ajustes o el puente",
    ("sky_claw/app_context.py", "_migrate_legacy_json"): "migra el JSON viejo sin cambiar de proveedor",
    ("sky_claw/app/comms/frontend_bridge.py", "_handle_get_config"): "solo informa si hay clave",
    ("sky_claw/app/gui/sky_claw_gui.py", "_on_settings_save"): "lee el formulario ya validado",
    ("sky_claw/app/gui/sky_claw_gui.py", "_build_settings_data"): "solo informa si hay clave",
    ("sky_claw/app/gui/views/forge_dashboard.py", "<módulo>"): "campo del formulario",
    ("sky_claw/app/comms/frontend_bridge.py", "<módulo>"): "lista de campos sensibles",
    ("sky_claw/config.py", "<módulo>"): "lista de claves sensibles",
    ("sky_claw/config.py", "_load_defaults"): "valor inicial vacío",
}


def _quienes_nombran_la_generica() -> set[tuple[str, str]]:
    encontrados: set[tuple[str, str]] = set()

    def recorrer(nodo: ast.AST, archivo: str, funcion: str) -> None:
        for hijo in ast.iter_child_nodes(nodo):
            if isinstance(hijo, ast.FunctionDef | ast.AsyncFunctionDef):
                recorrer(hijo, archivo, hijo.name)
                continue
            if (isinstance(hijo, ast.Constant) and hijo.value == "llm_api_key") or (
                isinstance(hijo, ast.Attribute) and hijo.attr == "llm_api_key"
            ):
                encontrados.add((archivo, funcion))
            recorrer(hijo, archivo, funcion)

    for carpeta in ("sky_claw", "local_scripts"):
        for ruta in sorted((RAIZ / carpeta).rglob("*.py")):
            texto = ruta.read_text(encoding="utf-8")
            if "llm_api_key" in texto:
                recorrer(ast.parse(texto), ruta.relative_to(RAIZ).as_posix(), "<módulo>")
    return encontrados


def test_quienes_nombran_la_clave_generica_estan_enumerados() -> None:
    assert _quienes_nombran_la_generica() == set(QUIENES_NOMBRAN_LA_GENERICA)


def test_los_que_aplican_la_regla_llaman_al_mismo_helper() -> None:
    for (archivo, funcion), motivo in QUIENES_NOMBRAN_LA_GENERICA.items():
        if not motivo.startswith("aplica la regla"):
            continue
        arbol = ast.parse((RAIZ / archivo).read_text(encoding="utf-8"))
        [definicion] = [
            n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name == funcion
        ]
        llamadas = {n.func.id for n in ast.walk(definicion) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        assert "clave_generica_es_de" in llamadas, (archivo, funcion)
