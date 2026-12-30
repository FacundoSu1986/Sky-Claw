"""El chat pide siempre un modelo que el proveedor todavía sirve.

Los proveedores cierran modelos. Cuando pasa, cambiar ``DEFAULT_MODEL`` no alcanza: el
asistente (``first_run.py``) guardaba el nombre sugerido en la config aunque el usuario
solo apretara Enter, y esa persona seguía pidiendo el modelo cerrado.

La propiedad: **ningún pedido sale con un predeterminado anterior de Sky-Claw**, venga de
la config, del hot-swap o de un ``model=`` por llamada. Y los nombres viven en un solo lugar.
"""

from __future__ import annotations

import importlib.util
import inspect
import logging
import pathlib
import re
import sys
import types
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import keyring
import pytest

from sky_claw.app.agent import providers
from sky_claw.app.agent.providers import (
    AnthropicProvider,
    DeepSeekProvider,
    LLMProvider,
    OllamaProvider,
    OpenAIProvider,
)
from sky_claw.config import Config

RAIZ = pathlib.Path(__file__).resolve().parents[1]

#: Predeterminado vigente y predeterminados anteriores de cada proveedor. Igualdad literal a propósito:
#: al cambiar un ``DEFAULT_MODEL``, el nombre viejo pasa a ``MODELOS_ANTERIORES`` en el mismo cambio.
MODELOS = {
    AnthropicProvider: ("claude-sonnet-5", {"claude-3-5-sonnet-20240620"}),
    DeepSeekProvider: ("deepseek-flash", {"deepseek-chat"}),
    OpenAIProvider: ("gpt-6-sol", {"gpt-5", "gpt-4o"}),
    OllamaProvider: ("llama3.1", set()),
}
ANTERIORES = [(clase, nombre) for clase, (_, viejos) in MODELOS.items() for nombre in sorted(viejos)]
DE_PAGO = [AnthropicProvider, DeepSeekProvider, OpenAIProvider]

_NOMBRE_DE_MODELO = re.compile(
    r"\b(?:claude-(?:\d|opus|sonnet|haiku|fable)|gpt-\d|deepseek-(?:chat|flash|v\d)|llama\d)"
)


def _crear(clase: type[LLMProvider], modelo: str = "") -> Any:
    return clase(model=modelo) if clase is OllamaProvider else clase("clave", model=modelo)  # type: ignore[call-arg]


async def _pedido(proveedor: Any, **kwargs: Any) -> dict[str, Any]:
    """Cuerpo JSON que ``chat`` le manda a la API."""
    respuesta = MagicMock(status=200)
    respuesta.json = AsyncMock(return_value={"choices": [], "content": []})
    respuesta.__aenter__ = AsyncMock(return_value=respuesta)
    respuesta.__aexit__ = AsyncMock(return_value=False)
    gateway = MagicMock()
    gateway.request = AsyncMock(return_value=respuesta)
    esquemas = [{"name": "search_mod", "description": "", "input_schema": {"type": "object"}}]
    await proveedor.chat([{"role": "user", "content": "hola"}], esquemas, MagicMock(), gateway, **kwargs)
    return gateway.request.call_args.kwargs["json"]


# --- Predeterminados ------------------------------------------------------------


def test_cada_proveedor_declara_su_predeterminado_y_los_anteriores() -> None:
    """Enumera los proveedores del módulo: uno nuevo rompe el test hasta que se lo agrega a la tabla."""
    clases = {
        c
        for _, c in inspect.getmembers(providers, inspect.isclass)
        if issubclass(c, LLMProvider) and c is not LLMProvider
    }
    assert {c: (c.DEFAULT_MODEL, set(c.MODELOS_ANTERIORES)) for c in clases} == MODELOS


@pytest.mark.parametrize(("clase", "anterior"), ANTERIORES)
async def test_un_predeterminado_anterior_guardado_se_cambia_por_el_vigente(
    clase: type[LLMProvider], anterior: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        proveedor = _crear(clase, anterior)

    assert proveedor.model == clase.DEFAULT_MODEL
    assert anterior in caplog.text and clase.DEFAULT_MODEL in caplog.text, "el cambio tiene que quedar en el registro"
    assert (await _pedido(proveedor))["model"] == clase.DEFAULT_MODEL


@pytest.mark.parametrize(("clase", "anterior"), ANTERIORES)
async def test_el_modelo_por_llamada_tampoco_sale_con_uno_anterior(clase: type[LLMProvider], anterior: str) -> None:
    assert (await _pedido(_crear(clase), model=anterior))["model"] == clase.DEFAULT_MODEL


@pytest.mark.parametrize("clase", list(MODELOS))
async def test_un_modelo_elegido_por_el_usuario_se_respeta(clase: type[LLMProvider]) -> None:
    assert (await _pedido(_crear(clase, "elegido")))["model"] == "elegido"
    assert (await _pedido(_crear(clase), model="elegido"))["model"] == "elegido"


# --- Qué acepta cada API ----------------------------------------------------------
#
# Sky-Claw pide el razonamiento en ``<thought>`` y no guarda el que las API devuelven aparte. Los modelos
# vigentes razonan salvo que se lo apague, y así DeepSeek y OpenAI rechazan una charla con herramientas.


async def test_anthropic_apaga_el_razonamiento_solo_en_su_predeterminado() -> None:
    assert (await _pedido(_crear(AnthropicProvider)))["thinking"] == {"type": "disabled"}
    # Sonnet 5.5 en adelante responde 400 a ese valor: con otro modelo no se manda nada.
    assert "thinking" not in await _pedido(_crear(AnthropicProvider, "claude-sonnet-5-6"))


@pytest.mark.parametrize("modelo", ["", "deepseek-v4-pro"])
async def test_deepseek_apaga_el_razonamiento_en_todos_sus_modelos(modelo: str) -> None:
    pedido = await _pedido(_crear(DeepSeekProvider, modelo))
    assert pedido["thinking"] == {"type": "disabled"}
    assert pedido["max_tokens"] == 4096


async def test_openai_manda_los_campos_que_acepta_un_modelo_que_razona() -> None:
    pedido = await _pedido(_crear(OpenAIProvider))
    assert pedido["reasoning_effort"] == "none", "con herramientas, Chat Completions exige «none»"
    assert pedido["max_completion_tokens"] == 4096
    assert "max_tokens" not in pedido, "los modelos que razonan rechazan max_tokens"


async def test_openai_con_otro_modelo_no_manda_el_esfuerzo() -> None:
    pedido = await _pedido(_crear(OpenAIProvider, "gpt-4.1"))
    assert "reasoning_effort" not in pedido
    assert pedido["max_completion_tokens"] == 4096


# --- Un solo lugar ----------------------------------------------------------------


def test_los_nombres_de_modelo_viven_solo_en_providers() -> None:
    """Enumera el código que se distribuye: una copia aparte es la que quedó vieja en ``first_run.py``."""
    con_nombres = {
        ruta.relative_to(RAIZ).as_posix()
        for carpeta in ("sky_claw", "scripts", "local_scripts")
        for ruta in (RAIZ / carpeta).rglob("*.py")
        if _NOMBRE_DE_MODELO.search(ruta.read_text(encoding="utf-8"))
    }
    assert con_nombres == {"sky_claw/app/agent/providers.py"}


def test_los_documentos_para_el_usuario_nombran_los_modelos_vigentes() -> None:
    documentos = [RAIZ / n for n in ("README.md", "QUICKSTART.md", "DEPLOYMENT.md")]
    documentos += [*(RAIZ / "docs/user").rglob("*.md"), *(RAIZ / "docs/api").rglob("*.md")]
    anteriores = re.compile("|".join(rf"{re.escape(nombre)}(?![\w.-])" for _, nombre in ANTERIORES))
    viejos = {d.relative_to(RAIZ).as_posix(): anteriores.findall(d.read_text(encoding="utf-8")) for d in documentos}
    assert {d: v for d, v in viejos.items() if v} == {}

    configuracion = (RAIZ / "docs/user/configuration.md").read_text(encoding="utf-8")
    assert [c.DEFAULT_MODEL for c in DE_PAGO if f"`{c.DEFAULT_MODEL}`" not in configuracion] == []


# --- El asistente inicial -----------------------------------------------------------


def _cargar_first_run() -> types.ModuleType:
    """``first_run.py`` no es un paquete importable: se carga por ruta, sin dejar su ``sys.path`` mutado."""
    ruta = RAIZ / "local_scripts" / "scripts" / "first_run.py"
    spec = importlib.util.spec_from_file_location("first_run_modelos", ruta)
    assert spec is not None and spec.loader is not None
    modulo = importlib.util.module_from_spec(spec)
    snapshot = list(sys.path)
    try:
        spec.loader.exec_module(modulo)
    finally:
        sys.path[:] = snapshot
    return modulo


async def _correr_asistente(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, toml: str, *, proveedores: tuple[str, ...] = ("",)
) -> tuple[str, Config]:
    """Corre el asistente sobre un ``config.toml`` real, con Enter a todo salvo los intentos de proveedor y la clave del LLM.

    Devuelve la pregunta por el modelo y la config como la lee el arranque siguiente.
    """
    ruta = tmp_path / "config.toml"
    ruta.write_text(toml, encoding="utf-8")
    (tmp_path / "ModOrganizer.exe").touch()
    for operacion in ("get_password", "set_password", "delete_password"):
        monkeypatch.setattr(keyring, operacion, lambda *_: None)
    first_run = _cargar_first_run()
    rutas = {"mo2_root": str(tmp_path), "skyrim_path": str(tmp_path)}
    monkeypatch.setattr(first_run, "Config", lambda: Config(ruta))
    monkeypatch.setattr(first_run.AutoDetector, "detect_all", AsyncMock(return_value=rutas))
    # La API key del LLM es obligatoria; Nexus y Telegram siguen siendo opcionales.
    monkeypatch.setattr(first_run.getpass, "getpass", lambda p: "clave" if p.startswith("API Key para") else "")
    preguntas: list[str] = []
    intentos = iter(proveedores)

    def _input(pregunta: str) -> str:
        preguntas.append(pregunta)
        return next(intentos) if pregunta.startswith("Proveedor") else ""

    monkeypatch.setattr("builtins.input", _input)
    await first_run.first_run_wizard()
    [pregunta] = [p for p in preguntas if p.startswith("Modelo")]
    return pregunta, Config(ruta)


def _nombre(clase: type[LLMProvider]) -> str:
    return clase.__name__.removesuffix("Provider").lower()


@pytest.mark.parametrize(("clase", "guardado"), [*((clase, "") for clase in DE_PAGO), *ANTERIORES])
async def test_enter_en_el_asistente_no_congela_un_nombre(
    clase: type[LLMProvider], guardado: str, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """Enter deja el campo vacío: cuando cambie el predeterminado, el usuario lo recibe sin hacer nada."""
    toml = f'llm_provider = "{_nombre(clase)}"\n{_nombre(clase)}_model = "{guardado}"\n'
    pregunta, config = await _correr_asistente(monkeypatch, tmp_path, toml)
    assert clase.DEFAULT_MODEL in pregunta
    assert getattr(config, f"{_nombre(clase)}_model") == ""


@pytest.mark.parametrize("clase", DE_PAGO)
async def test_el_asistente_conserva_un_modelo_elegido_a_mano(
    clase: type[LLMProvider], monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    toml = f'llm_provider = "{_nombre(clase)}"\n{_nombre(clase)}_model = "elegido"\n'
    pregunta, config = await _correr_asistente(monkeypatch, tmp_path, toml)
    assert "elegido" in pregunta
    assert getattr(config, f"{_nombre(clase)}_model") == "elegido"


@pytest.mark.parametrize(
    ("guardado", "intento", "aviso"),
    [
        ("deepseek", "antropic", "Proveedor no válido"),
        ("deepseek", " Ollama ", "Ollama todavía no funciona"),
        ("antropic", "", "Proveedor no válido"),
        ("ollama", "", "Ollama todavía no funciona"),
    ],
)
async def test_el_asistente_vuelve_a_preguntar_antes_de_elegir_el_modelo(
    guardado: str,
    intento: str,
    aviso: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Tanto el nombre escrito como el aceptado con Enter deben servir para el chat."""
    toml = f'llm_provider = "{guardado}"\nollama_model = "local"\n'
    pregunta, config = await _correr_asistente(monkeypatch, tmp_path, toml, proveedores=(intento, " OpenAI "))

    assert config.llm_provider == "openai"
    assert OpenAIProvider.DEFAULT_MODEL in pregunta
    assert config.ollama_model == "local"
    assert aviso in capsys.readouterr().out


@pytest.mark.parametrize(
    ("proveedor", "campo", "esperado"),
    [("anthropic", "anthropic_model", "elegido"), ("deepseek", "deepseek_model", "")],
    ids=["mismo-proveedor", "otro-proveedor"],
)
async def test_el_modelo_global_viejo_no_pasa_a_otro_proveedor(
    proveedor: str, campo: str, esperado: str, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """``Config`` copia ``llm_model`` al campo vacío del proveedor activo: DeepSeek recibiría uno de Anthropic."""
    toml = 'llm_provider = "anthropic"\nllm_model = "elegido"\n'
    _, config = await _correr_asistente(monkeypatch, tmp_path, toml, proveedores=(proveedor,))
    assert config.llm_provider == proveedor
    assert getattr(config, campo) == esperado
    assert config.anthropic_model == "elegido", "el que eligió para Anthropic se conserva aunque cambie de proveedor"
