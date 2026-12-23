"""El historial que sale hacia el proveedor siempre empareja llamadas y resultados.

Las APIs de Anthropic y OpenAI rechazan con 400 un ``tool_result`` sin su ``tool_use``
y viceversa. El historial se recorta en varios lugares (carga desde la DB, ventana del
loop, presupuesto de tokens) y un turno puede morir con la herramienta a medio correr;
la propiedad se verifica sobre lo que ``LLMRouter.chat`` ENVÍA, venga de donde venga.
"""

from __future__ import annotations

import ast
import asyncio
import copy
import json
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.agent import router as router_mod
from sky_claw.app.agent.historial_valido import RESULTADO_NO_REGISTRADO, emparejar_herramientas
from sky_claw.app.agent.providers import LLMProvider, _convert_messages_to_openai
from sky_claw.app.agent.router import LLMRouter
from sky_claw.app.agent.token_budget import TokenBudgetConfig, TokenBudgetManager


def _uso(*ids: str) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": [{"type": "tool_use", "id": i, "name": "search_mod", "input": {"n": i}} for i in ids],
    }


def _resultado(*ids: str) -> dict[str, Any]:
    return {"role": "user", "content": [{"type": "tool_result", "tool_use_id": i, "content": "ok"} for i in ids]}


def _ids(mensaje: dict[str, Any], tipo: str, clave: str) -> list[str]:
    contenido = mensaje["content"]
    if not isinstance(contenido, list):
        return []
    return [b[clave] for b in contenido if b.get("type") == tipo]


def _exigir_valido(mensajes: list[dict[str, Any]]) -> None:
    """Reglas de la API de Anthropic, y las equivalentes de OpenAI tras convertir."""
    assert mensajes
    for i, m in enumerate(mensajes):
        usos = _ids(m, "tool_use", "id")
        if usos:
            assert i + 1 < len(mensajes), "tool_use al final"
            assert sorted(_ids(mensajes[i + 1], "tool_result", "tool_use_id")) == sorted(usos)
        resultados = _ids(m, "tool_result", "tool_use_id")
        if resultados:
            assert i > 0, "tool_result huérfano al inicio"
            assert sorted(_ids(mensajes[i - 1], "tool_use", "id")) == sorted(resultados)

    pendientes: list[str] = []
    for m in _convert_messages_to_openai(mensajes):
        if m["role"] == "tool":
            assert m["tool_call_id"] in pendientes
            pendientes.remove(m["tool_call_id"])
        else:
            assert not pendientes, "tool_calls sin responder"
            pendientes = [c["id"] for c in m.get("tool_calls", [])]
    assert not pendientes


# --- Función pura ---------------------------------------------------------------


def test_historial_sano_no_cambia() -> None:
    mensajes = [
        {"role": "user", "content": "hola"},
        _uso("a", "b"),
        _resultado("a", "b"),
        {"role": "assistant", "content": [{"type": "text", "text": "listo"}]},
        {"role": "user", "content": "gracias"},
    ]
    original = copy.deepcopy(mensajes)
    assert emparejar_herramientas(mensajes) == original
    assert mensajes == original


def test_cualquier_corte_de_ventana_queda_valido_y_conserva_la_pregunta() -> None:
    completo: list[dict[str, Any]] = []
    for turno in range(3):
        completo += [
            {"role": "user", "content": f"pregunta {turno}"},
            _uso(f"a{turno}", f"b{turno}"),
            _resultado(f"a{turno}", f"b{turno}"),
            {"role": "assistant", "content": [{"type": "text", "text": "listo"}]},
        ]
    completo.append({"role": "user", "content": "pregunta final"})
    for desde in range(len(completo)):
        salida = emparejar_herramientas(completo[desde:])
        _exigir_valido(salida)
        assert salida[0]["role"] == "user"
        assert salida[-1] == {"role": "user", "content": "pregunta final"}


def test_llamada_interrumpida_recibe_resultado_que_no_invita_a_repetir() -> None:
    salida = emparejar_herramientas(
        [{"role": "user", "content": "ordená"}, _uso("x"), {"role": "user", "content": "¿y?"}]
    )
    _exigir_valido(salida)
    assert salida[2]["content"][0]["content"] == RESULTADO_NO_REGISTRADO
    assert salida[-1]["content"] == "¿y?"


def test_resultados_parciales_se_completan() -> None:
    salida = emparejar_herramientas([{"role": "user", "content": "q"}, _uso("a", "b"), _resultado("b")])
    _exigir_valido(salida)
    assert {b["tool_use_id"]: b["content"] for b in salida[2]["content"]} == {
        "a": RESULTADO_NO_REGISTRADO,
        "b": "ok",
    }


def test_ids_repetidos_entre_turnos_se_emparejan_por_vecindad() -> None:
    # Hay proveedores compatibles con OpenAI que reusan "call_0" en cada respuesta.
    mensajes = [{"role": "user", "content": "q"}, _uso("call_0"), _resultado("call_0")] * 2
    assert emparejar_herramientas(mensajes) == mensajes


@pytest.mark.parametrize("falta", ["id", "name"])
def test_tool_use_malformado_se_quita_con_su_resultado_y_deja_el_texto(falta: str) -> None:
    malo = {"type": "tool_use", "id": "m", "name": "search_mod", "input": {}}
    del malo[falta]
    salida = emparejar_herramientas(
        [
            {"role": "user", "content": "q"},
            {"role": "assistant", "content": [{"type": "text", "text": "busco"}, malo]},
            _resultado("m"),
            {"role": "user", "content": "sigo"},
        ]
    )
    assert salida == [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": [{"type": "text", "text": "busco"}]},
        {"role": "user", "content": "sigo"},
    ]


def test_sin_pregunta_humana_en_la_ventana_no_se_vacia() -> None:
    mensajes = [_resultado("viejo"), _uso("a"), _resultado("a")]
    assert emparejar_herramientas(mensajes) == [_uso("a"), _resultado("a")]


# --- Lo que el router envía de verdad --------------------------------------------


class _Grabador(LLMProvider):
    """Proveedor que valida cada pedido como lo haría la API y responde por guion."""

    def __init__(self, guion: list[dict[str, Any]] | None = None) -> None:
        self.guion = guion or []
        self.enviados: list[list[dict[str, Any]]] = []

    async def chat(self, messages, tools, session, gateway, *, system_prompt="", model=""):  # type: ignore[no-untyped-def]
        _exigir_valido(messages)
        self.enviados.append(copy.deepcopy(messages))
        if self.guion:
            return self.guion.pop(0)
        return {"stop_reason": "end_turn", "content": [{"type": "text", "text": "listo"}]}


def _pide(i: str, entrada: dict[str, Any] | None = None) -> dict[str, Any]:
    bloque = {"type": "tool_use", "id": i, "name": "search_mod", "input": entrada or {"n": i}}
    return {"stop_reason": "tool_use", "content": [bloque]}


@pytest.fixture()
async def router(tmp_path: pathlib.Path):  # type: ignore[no-untyped-def]
    herramientas = MagicMock()
    herramientas.tool_schemas.return_value = []
    herramientas.execute = AsyncMock(return_value='{"success": true}')
    r = LLMRouter(provider=_Grabador(), tool_registry=herramientas, db_path=str(tmp_path / "h.db"))
    await r.open()
    r._semantic_router.route = MagicMock(return_value={"intent": "CHAT_GENERAL", "confidence": 0.7})
    yield r
    await r.close()


async def _sembrar(r: LLMRouter, mensajes: list[dict[str, Any]]) -> None:
    for m in mensajes:
        contenido = m["content"]
        await r._save_message("c", m["role"], contenido if isinstance(contenido, str) else json.dumps(contenido))


@pytest.mark.parametrize("sobrantes", range(4))
async def test_chat_con_historial_largo_envia_un_pedido_valido(router: LLMRouter, sobrantes: int) -> None:
    turno = [
        {"role": "user", "content": "q"},
        _uso("a"),
        _resultado("a"),
        {"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
    ]
    await _sembrar(router, turno * 6 + turno[:sobrantes])
    assert await router.chat("última", MagicMock(), chat_id="c") == "listo"
    assert router._provider.enviados[-1][-1]["content"] == "última"


async def test_loop_de_herramientas_que_desborda_la_ventana(router: LLMRouter) -> None:
    await _sembrar(router, [{"role": "user", "content": "q"}, _uso("v"), _resultado("v")] * 7)
    router._provider.guion = [_pide(f"n{i}") for i in range(8)]
    assert await router.chat("última", MagicMock(), chat_id="c") == "listo"
    assert len(router._provider.enviados) == 9
    assert all({"role": "user", "content": "última"} in e for e in router._provider.enviados)


async def test_despues_del_freno_antibucle_el_chat_sigue_andando(router: LLMRouter) -> None:
    router._provider.guion = [_pide(f"r{i}", {"igual": 1}) for i in range(5)]
    assert await router.chat("buscá", MagicMock(), chat_id="c") == router_mod._TOOL_LOOP_RESPONSE
    router._provider.guion = []
    assert await router.chat("seguí", MagicMock(), chat_id="c") == "listo"


async def test_despues_de_cancelar_a_mitad_de_herramienta_el_chat_sigue_andando(router: LLMRouter) -> None:
    router._provider.guion = [_pide("x")]
    router._tools.execute = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await router.chat("ordená", MagicMock(), chat_id="c")
    assert await router.chat("¿y?", MagicMock(), chat_id="c") == "listo"
    assert RESULTADO_NO_REGISTRADO in json.dumps(router._provider.enviados[-1], ensure_ascii=False)


@pytest.mark.parametrize("accion", ["summarize", "truncate"])
@pytest.mark.parametrize("preservar", [2, 3, 4])
async def test_presupuesto_de_tokens_no_rompe_los_pares(router: LLMRouter, accion: str, preservar: int) -> None:
    presupuesto = TokenBudgetManager(TokenBudgetConfig(messages_to_preserve=preservar))
    presupuesto.check_budget = MagicMock(  # type: ignore[method-assign]
        return_value=MagicMock(action=accion)
    )
    router._token_budget = presupuesto
    await _sembrar(router, [{"role": "user", "content": "q"}, _uso("a"), _resultado("a")] * 3)
    assert await router.chat("última", MagicMock(), chat_id="c") == "listo"


async def test_llamada_sin_id_se_ejecuta_y_el_modelo_ve_su_resultado(router: LLMRouter) -> None:
    respuesta = _pide("x")
    del respuesta["content"][0]["id"]
    router._provider.guion = [respuesta]
    assert await router.chat("buscá", MagicMock(), chat_id="c") == "listo"
    router._tools.execute.assert_awaited_once()
    assert "success" in json.dumps(router._provider.enviados[-1][-1])


@pytest.mark.parametrize("falla", [False, True])
async def test_modo_xml_conserva_la_llamada_junto_a_su_respuesta(router: LLMRouter, falla: bool) -> None:
    """En modo XML la respuesta de la herramienta es texto de usuario, pero no es una pregunta."""
    llamada = '<tool_call>{"name": "search_mod", "arguments": {"n": 1}}</tool_call>'
    router._xml_tool_calling = True
    router._max_context = 2
    router._tools.xml_tool_prompt_block.return_value = ""
    if falla:
        router._tools.execute = AsyncMock(side_effect=ValueError("no anda"))
    router._provider.guion = [{"stop_reason": "end_turn", "content": [{"type": "text", "text": llamada}]}]
    assert await router.chat("buscá", MagicMock(), chat_id="c") == "listo"
    asistente, respuesta = router._provider.enviados[-1]
    assert asistente["content"][0]["text"] == llamada
    assert respuesta["content"].startswith("[Tool Error]" if falla else "[Tool Result]")


def test_todo_envio_del_loop_pasa_por_el_emparejador() -> None:
    """Ancla: ``chat_kwargs`` sale del emparejador y nada recorta ``messages`` en el medio."""
    arbol = ast.parse(pathlib.Path(router_mod.__file__).read_text(encoding="utf-8"))
    chat = next(n for n in ast.walk(arbol) if isinstance(n, ast.AsyncFunctionDef) and n.name == "chat")
    asignaciones = sorted(
        (n for n in ast.walk(chat) if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "messages"),
        key=lambda n: n.lineno,
    )
    envio = next(
        n.lineno for n in ast.walk(chat) if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "chat_kwargs"
    )
    ultima = [n for n in asignaciones if n.lineno < envio][-1]
    assert ast.unparse(ultima.value) == "emparejar_herramientas(messages)"
    envios = [n for n in ast.walk(chat) if isinstance(n, ast.Call) and ast.unparse(n.func).endswith(".chat")]
    assert [ast.unparse(n) for n in envios] == ["provider_snapshot.chat(**chat_kwargs)"]
