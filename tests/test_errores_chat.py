"""Errores y plazos del chat (#1271), sin salir a Internet."""

from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer
from tenacity import wait_none

from sky_claw.app.agent.providers import AnthropicProvider, DeepSeekProvider, OllamaProvider, OpenAIProvider
from sky_claw.app.agent.router import LLMRouter, _provider_chat_timeout
from sky_claw.app.security.network_gateway import NetworkGatewayTimeoutError
from sky_claw.app.web.app import WebApp

REMOTOS = (AnthropicProvider, DeepSeekProvider, OpenAIProvider)


@pytest.fixture
async def chat(tmp_path, monkeypatch):
    monkeypatch.setenv("SKY_CLAW_DEV_NO_AUTH", "1")
    gateway = MagicMock()
    gateway.request = AsyncMock()
    router = LLMRouter(
        provider=OpenAIProvider("clave-ficticia"),
        nombre_proveedor="openai",
        gateway=gateway,
        db_path=str(tmp_path / "chat.db"),
        registry_db=str(tmp_path / "registro.db"),
    )
    await router.open()
    try:
        async with TestClient(TestServer(WebApp(router, MagicMock()).create_app())) as client:
            yield client, router, gateway
    finally:
        await router.close()


async def test_plazo_local_usa_el_proveedor_del_turno(chat):
    client, router, gateway = chat
    await router.set_provider(OllamaProvider())

    async def cambiar_durante_el_turno(*args, **kwargs):
        # Al vencer el plazo, tanto el proveedor de arranque como el actual son de pago.
        await router.set_provider(OpenAIProvider("clave-ficticia"))
        raise NetworkGatewayTimeoutError("plazo simulado")

    gateway.request.side_effect = cambiar_durante_el_turno
    aviso = (await (await client.post("/api/chat", json={"message": "hola"})).json())["response"]
    gateway.request.assert_awaited_once()
    assert "plazo" in aviso and "cobro" not in aviso


async def test_conexion_rechazada_antes_del_envio_no_avisa_cobro(chat, monkeypatch):
    client, _, gateway = chat
    monkeypatch.setattr(OpenAIProvider.chat.retry, "wait", wait_none())
    gateway.request.side_effect = aiohttp.ClientConnectorError(MagicMock(), ConnectionRefusedError("simulado"))
    aviso = (await (await client.post("/api/chat", json={"message": "hola"})).json())["response"]
    assert gateway.request.await_count == 5
    assert "conexión" in aviso and "cobro" not in aviso


@pytest.mark.parametrize("clase", REMOTOS)
@pytest.mark.parametrize("corte", [TimeoutError, aiohttp.ServerDisconnectedError, aiohttp.ClientConnectionError])
async def test_corte_durante_lectura_no_repite_post(chat, clase, corte, monkeypatch):
    client, router, gateway = chat
    proveedor = clase("clave-ficticia")
    monkeypatch.setattr(clase.chat.retry, "wait", wait_none())
    await router.set_provider(proveedor)
    respuesta = gateway.request.return_value.__aenter__.return_value
    respuesta.status = 200
    respuesta.raise_for_status = MagicMock()
    respuesta.json = AsyncMock(side_effect=corte())
    async with client.ws_connect("/ws/ui") as ws:
        await ws.send_json({"type": "command", "command": "chat", "payload": {"text": "hola"}})
        aviso = (await ws.receive_json(timeout=5))["payload"]["response"]
    assert gateway.request.await_count == 1
    assert gateway.request.call_args.args[0] == "POST"
    plazo = gateway.request.call_args.kwargs["timeout"]
    assert plazo.total == _provider_chat_timeout(proveedor) == 120
    assert plazo.connect == 10
    assert "cobro" in aviso


@pytest.mark.parametrize("estado, pista", [(400, "openai_model"), (404, "openai_model"), (401, "API key")])
async def test_error_del_proveedor_por_http(chat, estado, pista):
    client, router, gateway = chat
    await router.set_provider(OpenAIProvider("clave-ficticia"))
    respuesta = gateway.request.return_value.__aenter__.return_value
    respuesta.status = estado
    respuesta.json = AsyncMock(return_value={"error": {"code": "model_not_found", "message": "privado"}})
    respuesta.raise_for_status = MagicMock(side_effect=aiohttp.ClientResponseError(MagicMock(), (), status=estado))
    aviso = (await (await client.post("/api/chat", json={"message": "hola"})).json())["response"]
    assert pista in aviso
    assert "privado" not in aviso
    assert ("API key" in aviso) == (estado == 401)


async def test_proveedor_desconocido_no_pide_clave(tmp_path):
    router = LLMRouter(arrancar_sin_proveedor=True, nombre_proveedor="opneai", db_path=str(tmp_path / "chat.db"))
    await router.open()
    try:
        aviso = await router.chat("hola", MagicMock(), chat_id="prueba")
        assert "llm_provider" in aviso and "API key" not in aviso
    finally:
        await router.close()
