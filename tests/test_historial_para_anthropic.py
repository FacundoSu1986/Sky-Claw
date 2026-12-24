"""Una charla larga sigue andando con Anthropic.

Sky-Claw edita el historial entre un mensaje y el siguiente: al crecer lo resume (el resumen entra como un
mensaje ``role: "system"``), recorta la ventana y cambia el prompt de sistema. DeepSeek y OpenAI lo toleran;
la Messages API responde 400 en dos casos:

- un ``role: "system"`` al principio de ``messages``, que es donde queda el resumen;
- un bloque de razonamiento devuelto después de que cambió algo anterior a él.

La propiedad se verifica con el router y el proveedor reales; solo la red es falsa, y aplica esas reglas.
"""

from __future__ import annotations

import copy
import json
import pathlib
from typing import Any
from unittest.mock import MagicMock

import aiohttp
import pytest
from yarl import URL

from sky_claw.app.agent.providers import (
    AnthropicProvider,
    _convert_messages_to_anthropic,
    _convert_messages_to_openai,
)
from sky_claw.app.agent.router import LLMRouter
from sky_claw.app.agent.token_budget import TokenBudgetConfig, TokenBudgetManager

_RESUMEN = {"role": "system", "content": "CONTEXT SUMMARY (auto-generated):\n[user]: hola"}
_RAZONAMIENTO = {"type": "thinking", "thinking": "", "signature": "firma"}
_RAZONAMIENTO_CIFRADO = {"type": "redacted_thinking", "data": "xxx"}
_TEXTO = {"type": "text", "text": "Listo"}
_LLAMADA = {"type": "tool_use", "id": "t1", "name": "search_mod", "input": {}}
_RESULTADO = {"type": "tool_result", "tool_use_id": "t1", "content": "ok"}


class TestConversion:
    def test_el_resumen_viaja_como_mensaje_del_usuario(self) -> None:
        pregunta = {"role": "user", "content": "¿y ahora?"}
        assert _convert_messages_to_anthropic([_RESUMEN, pregunta]) == [{**_RESUMEN, "role": "user"}, pregunta]

    def test_se_quita_el_razonamiento_y_se_conserva_el_resto(self) -> None:
        historial = [
            {"role": "user", "content": "buscá"},
            {"role": "assistant", "content": [_RAZONAMIENTO, _TEXTO, _RAZONAMIENTO_CIFRADO, _LLAMADA]},
            {"role": "user", "content": [_RESULTADO]},
        ]
        assert _convert_messages_to_anthropic(historial) == [
            historial[0],
            {"role": "assistant", "content": [_TEXTO, _LLAMADA]},
            historial[2],
        ]

    def test_un_mensaje_que_era_solo_razonamiento_no_queda_vacio(self) -> None:
        """La API rechaza un mensaje sin contenido: se omite entero."""
        pregunta = {"role": "user", "content": "¿seguís ahí?"}
        historial = [pregunta, {"role": "assistant", "content": [_RAZONAMIENTO]}, pregunta]
        assert _convert_messages_to_anthropic(historial) == [pregunta, pregunta]

    def test_no_toca_el_historial_de_entrada(self) -> None:
        historial = [_RESUMEN, {"role": "assistant", "content": [_RAZONAMIENTO, _TEXTO]}]
        antes = copy.deepcopy(historial)
        _convert_messages_to_anthropic(historial)
        assert historial == antes

    def test_los_demas_proveedores_siguen_recibiendo_el_resumen_como_system(self) -> None:
        """DeepSeek, OpenAI y Ollama comparten conversor y aceptan ese rol: para ellos no cambia nada."""
        assert _convert_messages_to_openai([_RESUMEN]) == [_RESUMEN]


class _Respuesta:
    def __init__(self, status: int, datos: dict[str, Any]) -> None:
        self.status = status
        self._datos = datos

    async def __aenter__(self) -> _Respuesta:
        return self

    async def __aexit__(self, *_: object) -> bool:
        return False

    async def text(self) -> str:
        return json.dumps(self._datos)

    async def json(self) -> dict[str, Any]:
        return self._datos

    def raise_for_status(self) -> None:
        if self.status >= 400:
            info = MagicMock(real_url=URL("https://api.anthropic.com/v1/messages"))
            raise aiohttp.ClientResponseError(info, (), status=self.status, message=str(self._datos))


class _ApiDeAnthropic:
    """Red falsa que rechaza lo mismo que la Messages API y, si ``razona``, firma su razonamiento."""

    def __init__(self, *, razona: bool) -> None:
        self.razona = razona
        self.pedidos: list[dict[str, Any]] = []
        self.rechazos: list[str] = []

    @staticmethod
    def _firma(cuerpo: dict[str, Any], hasta: int) -> str:
        return json.dumps([cuerpo.get("system"), cuerpo["tools"], cuerpo["messages"][:hasta]], sort_keys=True)

    def _motivo_de_rechazo(self, cuerpo: dict[str, Any]) -> str | None:
        for i, mensaje in enumerate(cuerpo["messages"]):
            if mensaje["role"] not in {"user", "assistant"}:
                return f"messages.{i}: rol {mensaje['role']} no admitido"
            if not mensaje["content"]:
                return f"messages.{i}: contenido vacío"
            if isinstance(mensaje["content"], list):
                firmas = [b["signature"] for b in mensaje["content"] if b["type"] == "thinking"]
                if any(f != self._firma(cuerpo, i) for f in firmas):
                    return f"messages.{i}: el razonamiento no corresponde a esta conversación"
        return None if cuerpo["messages"][0]["role"] == "user" else "messages.0: tiene que ser del usuario"

    async def request(self, _metodo: str, _url: str, _sesion: Any, *, json: dict[str, Any], **_: Any) -> _Respuesta:
        cuerpo = copy.deepcopy(json)
        self.pedidos.append(cuerpo)
        motivo = self._motivo_de_rechazo(cuerpo)
        if motivo is not None:
            self.rechazos.append(motivo)
            return _Respuesta(400, {"error": motivo})
        contenido: list[dict[str, Any]] = [{"type": "text", "text": f"respuesta {len(self.pedidos)} " + "x" * 300}]
        if self.razona:
            firma = self._firma(cuerpo, len(cuerpo["messages"]))
            contenido.insert(0, {"type": "thinking", "thinking": "", "signature": firma})
        return _Respuesta(200, {"stop_reason": "end_turn", "content": contenido})


@pytest.mark.parametrize("razona", [False, True])
async def test_una_charla_larga_no_se_corta(tmp_path: pathlib.Path, razona: bool) -> None:
    api = _ApiDeAnthropic(razona=razona)
    router = LLMRouter(provider=AnthropicProvider("clave"), db_path=str(tmp_path / "h.db"), gateway=api)
    # Presupuesto chico para llegar al resumen en pocos mensajes; los umbrales son los de producción. Diez
    # respuestas (lo que entra en la ventana) ocupan cerca del 80 %: resume, y nunca llega a rechazar.
    router._token_budget = TokenBudgetManager(TokenBudgetConfig(max_context_tokens=1_000))
    router._semantic_router.route = MagicMock(  # type: ignore[method-assign]
        return_value={"intent": "CHAT_GENERAL", "confidence": 0.7}
    )
    await router.open()
    try:
        respuestas = [await router.chat(f"pregunta {i}", MagicMock(), chat_id="c") for i in range(14)]
    finally:
        await router.close()

    assert api.rechazos == []
    assert all(r.startswith("respuesta ") for r in respuestas)
    assert [p["messages"][-1]["content"] for p in api.pedidos] == [f"pregunta {i}" for i in range(14)]
    # Sin esto el test pasaría en verde sin haber llegado nunca al resumen.
    resumidos = [p for p in api.pedidos if str(p["messages"][0]["content"]).startswith("CONTEXT SUMMARY")]
    assert resumidos and {p["messages"][0]["role"] for p in resumidos} == {"user"}
