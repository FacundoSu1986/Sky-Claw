"""Sky-Claw nunca elige Ollama si el usuario no lo eligió.

Antes, si faltaba la API key del proveedor configurado, el arranque caía en
silencio a ``OllamaProvider`` (``app_context``) y ``create_provider()`` sin
nombre hacía lo mismo. Ollama hoy está bloqueado por el gateway (P6), así que
el usuario terminaba con un chat roto y un "Error Critico" genérico, sin saber
que lo que faltaba era su API key.

Propiedades que ancla este archivo:

1. *Ollama solo se construye cuando el usuario lo nombra*: el único
   ``OllamaProvider(...)`` de todo ``sky_claw/`` vive en la rama
   ``name == "ollama"`` de ``create_provider`` (enumerado por AST: un fallback
   nuevo en cualquier módulo rompe el test).
2. *Sin proveedor, el chat lo dice claro*: el router sin provider responde un
   mensaje accionable, no ensucia el historial y el hot-swap lo recupera sin
   reiniciar.
"""

from __future__ import annotations

import ast
import pathlib
from typing import Any
from unittest.mock import MagicMock

import pytest

from sky_claw.app.agent.providers import LLMProvider, ProviderConfigError, create_provider
from sky_claw.app.agent.router import MENSAJE_SIN_PROVEEDOR, LLMRouter
from sky_claw.app.security.network_gateway import NetworkGateway

RAIZ = pathlib.Path(__file__).resolve().parent.parent / "sky_claw"


# ------------------------------------------------------------------
# 1. create_provider no adivina Ollama
# ------------------------------------------------------------------


@pytest.mark.parametrize("nombre", [None, ""])
def test_create_provider_sin_nombre_ni_key_no_cae_a_ollama(nombre: str | None) -> None:
    with pytest.raises(ProviderConfigError):
        create_provider(provider_name=nombre)


def _construcciones_de_ollama() -> set[tuple[str, str]]:
    """(archivo, función contenedora) de cada ``OllamaProvider(...)`` en sky_claw/."""
    encontradas: set[tuple[str, str]] = set()
    for archivo in sorted(RAIZ.rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"), filename=str(archivo))
        for funcion in ast.walk(arbol):
            if not isinstance(funcion, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for nodo in ast.walk(funcion):
                if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == "OllamaProvider":
                    encontradas.add((archivo.relative_to(RAIZ.parent).as_posix(), funcion.name))
    return encontradas


def test_ollama_solo_se_construye_en_la_rama_explicita_de_la_fabrica() -> None:
    assert _construcciones_de_ollama() == {("sky_claw/app/agent/providers.py", "create_provider")}


def test_dentro_de_la_fabrica_ollama_solo_sale_de_su_rama_explicita() -> None:
    fuente = (RAIZ / "app" / "agent" / "providers.py").read_text(encoding="utf-8")
    fabrica = fuente.split("def create_provider(", 1)[1]
    assert fabrica.count("OllamaProvider(") == 1
    rama = fabrica.split('if name == "ollama":', 1)[1].split("raise ProviderConfigError", 1)[0]
    assert "OllamaProvider(" in rama


# ------------------------------------------------------------------
# 2. Router sin proveedor
# ------------------------------------------------------------------


class _ProveedorFijo(LLMProvider):
    async def chat(self, messages: Any, tools: Any, session: Any, gateway: Any, **kwargs: Any) -> dict[str, Any]:
        return {"stop_reason": "end_turn", "content": [{"type": "text", "text": "hola desde el proveedor"}]}


@pytest.fixture()
async def router_sin_proveedor(tmp_path: pathlib.Path) -> LLMRouter:
    r = LLMRouter(
        provider=None,
        db_path=str(tmp_path / "chat_history.db"),
        gateway=MagicMock(spec=NetworkGateway),
        arrancar_sin_proveedor=True,
    )
    await r.open()
    r._semantic_router.route = MagicMock(  # type: ignore[method-assign]
        return_value={"intent": "CHAT_GENERAL", "confidence": 0.7, "parameters": {}}
    )
    yield r  # type: ignore[misc]
    await r.close()


def test_sin_el_permiso_explicito_el_router_sigue_exigiendo_proveedor() -> None:
    # BUG-002 intacto: el permiso es opt-in y solo lo pide el arranque de la app.
    with pytest.raises(ValueError):
        LLMRouter(provider=None, gateway=MagicMock(spec=NetworkGateway))
    with pytest.raises(ValueError):
        LLMRouter(provider=None, gateway=MagicMock(spec=NetworkGateway), api_key="x", arrancar_sin_proveedor=True)


def test_el_arranque_de_la_app_pide_router_sin_proveedor() -> None:
    # Sin este permiso, quitar el fallback a Ollama tumbaría el arranque con
    # ValueError cuando falta la API key (vault=None es el caso por defecto).
    arbol = ast.parse((RAIZ / "app_context.py").read_text(encoding="utf-8"))
    llamadas = [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == "LLMRouter"
    ]
    assert len(llamadas) == 1
    permiso = {k.arg: k.value for k in llamadas[0].keywords}.get("arrancar_sin_proveedor")
    assert isinstance(permiso, ast.Constant) and permiso.value is True


async def _filas_de_historial(router: LLMRouter, chat_id: str) -> int:
    assert router._conn is not None
    async with router._conn.execute("SELECT COUNT(*) FROM chat_history WHERE chat_id = ?", (chat_id,)) as cur:
        fila = await cur.fetchone()
    assert fila is not None
    return int(fila[0])


async def test_chat_sin_proveedor_responde_claro_y_no_ensucia_el_historial(router_sin_proveedor: LLMRouter) -> None:
    respuesta = await router_sin_proveedor.chat("hola", MagicMock(), chat_id="sin-prov")
    assert respuesta == MENSAJE_SIN_PROVEEDOR
    assert "API key" in respuesta
    assert await _filas_de_historial(router_sin_proveedor, "sin-prov") == 0


async def test_el_hot_swap_recupera_el_chat_sin_reiniciar(router_sin_proveedor: LLMRouter) -> None:
    assert await router_sin_proveedor.chat("hola", MagicMock(), chat_id="swap") == MENSAJE_SIN_PROVEEDOR
    await router_sin_proveedor.set_provider(_ProveedorFijo())
    assert await router_sin_proveedor.chat("hola", MagicMock(), chat_id="swap") == "hola desde el proveedor"


async def test_complete_simple_sin_proveedor_sigue_fallando_cerrado(router_sin_proveedor: LLMRouter) -> None:
    # El advisor de IA depende de este RuntimeError para degradar a manual_only:
    # devolverle el mensaje como texto lo haría pasar por un consejo del modelo.
    with pytest.raises(RuntimeError):
        await router_sin_proveedor.complete_simple("sys", "user", MagicMock())


# ------------------------------------------------------------------
# 3. Ollama elegido explícitamente no exige API key en NINGÚN camino
# ------------------------------------------------------------------
# Review Codex #1234: la verificación de key del arranque era incondicional, así que
# quien eligió ollama caía en "falta la API key" (antes lo tapaba el fallback). Los tres
# caminos que deciden si un proveedor exige key (arranque, hot-reload, _is_configured)
# pasan ahora por el mismo helper.


def test_ollama_no_exige_api_key_y_los_proveedores_cloud_si() -> None:
    from sky_claw.app_context import proveedor_exige_api_key

    assert proveedor_exige_api_key("ollama") is False
    assert proveedor_exige_api_key(" Ollama ") is False
    for nube in ("anthropic", "deepseek", "openai"):
        assert proveedor_exige_api_key(nube) is True


def test_arranque_con_ollama_elegido_y_sin_key_no_pide_key() -> None:
    from types import SimpleNamespace

    from sky_claw.app_context import resolver_api_key_de_arranque

    cfg = SimpleNamespace(llm_api_key="", ollama_api_key="")
    assert resolver_api_key_de_arranque(cfg, "ollama") == ""


def test_arranque_con_nube_sin_key_sigue_fallando_de_configuracion() -> None:
    from types import SimpleNamespace

    from sky_claw.app_context import resolver_api_key_de_arranque

    cfg = SimpleNamespace(llm_api_key="", deepseek_api_key="")
    with pytest.raises(ProviderConfigError):
        resolver_api_key_de_arranque(cfg, "deepseek")
    cfg_generica = SimpleNamespace(llm_provider="deepseek", llm_api_key="clave-generica", deepseek_api_key="")
    assert resolver_api_key_de_arranque(cfg_generica, "deepseek") == "clave-generica"


def test_ningun_camino_de_app_context_compara_ollama_a_mano() -> None:
    # Ancla que enumera: toda decisión "¿exige key?" pasa por proveedor_exige_api_key.
    # Una comparación nueva contra "ollama" en app_context.py rompe el test.
    arbol = ast.parse((RAIZ / "app_context.py").read_text(encoding="utf-8"))
    comparaciones = [
        nodo.lineno
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Compare)
        and any(isinstance(c, ast.Constant) and c.value == "ollama" for c in [nodo.left, *nodo.comparators])
    ]
    assert comparaciones == [_linea_del_helper()]


def _linea_del_helper() -> int:
    arbol = ast.parse((RAIZ / "app_context.py").read_text(encoding="utf-8"))
    helper = next(n for n in arbol.body if isinstance(n, ast.FunctionDef) and n.name == "proveedor_exige_api_key")
    return next(
        n.lineno
        for n in ast.walk(helper)
        if isinstance(n, ast.Compare)
        and any(isinstance(c, ast.Constant) and c.value == "ollama" for c in [n.left, *n.comparators])
    )


# --- Nombre del proveedor normalizado una sola vez (review CodeRabbit #1234) ---
# Un TOML editado a mano con " DeepSeek " buscaba "  DeepSeek _api_key" y fallaba;
# el hot-reload ya normalizaba y el arranque no. Ahora los dos pasan por el helper.


@pytest.mark.parametrize(
    ("crudo", "esperado"),
    [(" DeepSeek ", "deepseek"), ("OLLAMA", "ollama"), ("anthropic", "anthropic"), ("", ""), (None, "")],
)
def test_normalizar_nombre_de_proveedor(crudo: str | None, esperado: str) -> None:
    from sky_claw.app_context import normalizar_nombre_de_proveedor

    assert normalizar_nombre_de_proveedor(crudo) == esperado


def test_nombre_con_espacios_encuentra_su_key_especifica() -> None:
    from types import SimpleNamespace

    from sky_claw.app_context import normalizar_nombre_de_proveedor, resolver_api_key_de_arranque

    cfg = SimpleNamespace(llm_api_key="", deepseek_api_key="clave-especifica")
    nombre = normalizar_nombre_de_proveedor(" DeepSeek ")
    assert resolver_api_key_de_arranque(cfg, nombre) == "clave-especifica"


def _llamadas_a(funcion: ast.AST, nombre: str) -> int:
    return sum(
        1 for n in ast.walk(funcion) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == nombre
    )


def test_arranque_y_hot_reload_normalizan_con_el_mismo_helper() -> None:
    # Ancla que enumera: los dos caminos que eligen proveedor (arranque y hot-reload)
    # normalizan con el helper, y no queda ningún .strip().lower() suelto fuera de él.
    arbol = ast.parse((RAIZ / "app_context.py").read_text(encoding="utf-8"))
    funciones = {n.name: n for n in ast.walk(arbol) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for camino in ("_start_full_inner", "reload_llm_provider", "proveedor_exige_api_key"):
        assert _llamadas_a(funciones[camino], "normalizar_nombre_de_proveedor") >= 1, camino

    sueltos = [
        n.lineno
        for nombre, f in funciones.items()
        if nombre != "normalizar_nombre_de_proveedor"
        for n in ast.walk(f)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "lower"
        and isinstance(n.func.value, ast.Call)
        and isinstance(n.func.value.func, ast.Attribute)
        and n.func.value.func.attr == "strip"
    ]
    assert sueltos == []
