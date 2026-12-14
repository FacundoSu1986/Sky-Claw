"""«Modo local», solo en la PC: el toggle de la ventana viaja con el mensaje del chat y se arma para ESE turno.

Propiedad: *solo el turno de chat de la GUI (``/ws/ui``) con el toggle en ``True`` ve «Modo local»
armado*. ``/api/chat``, Telegram y la CLI ven el default ``False`` y siguen pidiendo aprobación. La
receta de comportamiento por tool vive en ``test_aprobacion_corridas_agente.py``; acá se ancla el
cableado: quién arma el ContextVar (censo por AST, igualdad literal) y que el toggle llegue del
click hasta el router.
"""

from __future__ import annotations

import ast
import asyncio
import json
import pathlib
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from sky_claw.app.gui.agent_communication import AgentCommunicationClient
from sky_claw.app.gui.controllers.chat_controller import ChatController
from sky_claw.app.security.modo_local_del_pedido import modo_local_del_pedido, pedido_local_con_modo_local
from sky_claw.app.web.app import WebApp

RAIZ = pathlib.Path(__file__).resolve().parent.parent


class _RouterQueMira:
    """Router doble: anota si el turno llegó con «Modo local» armado."""

    def __init__(self) -> None:
        self.vistos: list[bool] = []

    async def chat(self, message: str, session: Any, *, chat_id: str) -> str:
        self.vistos.append(pedido_local_con_modo_local())
        return "ok"


@pytest.fixture
async def cliente(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SKY_CLAW_DEV_NO_AUTH", "1")
    router = _RouterQueMira()
    client = TestClient(TestServer(WebApp(router=router, session=None).create_app()))  # type: ignore[arg-type]
    await client.start_server()
    try:
        yield client, router
    finally:
        await client.close()


# ---------------------------------------------------------------------------
# El ContextVar
# ---------------------------------------------------------------------------


def test_por_defecto_no_esta_armado() -> None:
    assert pedido_local_con_modo_local() is False


@pytest.mark.parametrize(
    ("valor", "armado"), [(True, True), (False, False), (None, False), ("true", False), (1, False)]
)
def test_solo_el_booleano_true_lo_arma_y_al_salir_se_desarma(valor: object, armado: bool) -> None:
    with modo_local_del_pedido(valor):
        assert pedido_local_con_modo_local() is armado
    assert pedido_local_con_modo_local() is False


async def test_las_tasks_hijas_del_turno_lo_ven_y_las_ajenas_no() -> None:
    with modo_local_del_pedido(True):
        hija = asyncio.create_task(_leer())
    ajena = asyncio.create_task(_leer())
    assert await hija is True
    assert await ajena is False


async def _leer() -> bool:
    return pedido_local_con_modo_local()


# ---------------------------------------------------------------------------
# El daemon: /ws/ui lo arma con el toggle del frame; /api/chat nunca
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "armado"),
    [
        ({"text": "ordená", "modo_local": True}, True),
        ({"text": "ordená", "modo_local": False}, False),
        ({"text": "ordená"}, False),
        ({"text": "ordená", "modo_local": "true"}, False),
    ],
    ids=["prendido", "apagado", "ausente", "string"],
)
async def test_ws_ui_arma_modo_local_solo_con_el_toggle_en_true(cliente, payload: dict, armado: bool) -> None:
    client, router = cliente
    async with client.ws_connect("/ws/ui") as ws:
        await ws.send_json({"type": "command", "command": "chat", "payload": payload})
        await ws.receive_json(timeout=5)

    assert router.vistos == [armado]
    assert pedido_local_con_modo_local() is False


async def test_ws_ui_no_arrastra_el_modo_local_al_turno_siguiente(cliente) -> None:
    client, router = cliente
    async with client.ws_connect("/ws/ui") as ws:
        await ws.send_json({"type": "command", "command": "chat", "payload": {"text": "a", "modo_local": True}})
        await ws.receive_json(timeout=5)
        await ws.send_json({"type": "command", "command": "chat", "payload": {"text": "b"}})
        await ws.receive_json(timeout=5)

    assert router.vistos == [True, False]


async def test_api_chat_nunca_arma_modo_local(cliente) -> None:
    client, router = cliente
    respuesta = await client.post("/api/chat", json={"message": "ordená", "modo_local": True})

    assert respuesta.status == 200
    assert router.vistos == [False]


# ---------------------------------------------------------------------------
# La GUI: el toggle de la ventana viaja con el mensaje
# ---------------------------------------------------------------------------


class _ClienteQueAnota:
    def __init__(self) -> None:
        self.enviados: list[tuple[str, bool]] = []

    async def send_chat_message(self, text: str, *, modo_local: bool = False) -> bool:
        self.enviados.append((text, modo_local))
        return True


@pytest.mark.parametrize("modo_local", [True, False])
async def test_el_chat_de_la_gui_manda_el_toggle_con_el_mensaje(modo_local: bool) -> None:
    cliente = _ClienteQueAnota()
    controlador = ChatController(app_state=MagicMock(), event_bus=MagicMock(), agent_client_factory=lambda: cliente)

    await controlador.handle_send_message("ordená", modo_local=modo_local)

    assert cliente.enviados == [("ordená", modo_local)]


@pytest.mark.parametrize(("modo_local", "en_el_frame"), [(True, True), (False, False), ("true", False)])
async def test_el_cliente_del_daemon_pone_el_toggle_en_el_frame(modo_local: Any, en_el_frame: bool) -> None:
    enviados: list[str] = []

    class _Socket:
        async def send(self, data: str) -> None:
            enviados.append(data)

    cliente = AgentCommunicationClient(daemon_url="ws://localhost:8765/ws/ui")
    cliente._ws = _Socket()  # type: ignore[assignment]

    assert await cliente.send_chat_message("ordená", modo_local=modo_local) is True
    [frame] = enviados
    assert json.loads(frame)["payload"] == {"text": "ordená", "modo_local": en_el_frame}


def test_la_gui_lee_el_toggle_de_la_ventana_al_enviar() -> None:
    """El callback ``on_send_message`` pasa ``modo_local=modo_local_enabled()``: el único punto con cliente."""
    arbol = ast.parse((RAIZ / "sky_claw/app/gui/sky_claw_gui.py").read_text(encoding="utf-8"))
    llamadas = [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call)
        and isinstance(nodo.func, ast.Attribute)
        and nodo.func.attr == "handle_send_message"
    ]
    assert len(llamadas) == 1
    [kw] = [k for k in llamadas[0].keywords if k.arg == "modo_local"]
    assert isinstance(kw.value, ast.Call) and isinstance(kw.value.func, ast.Name)
    assert kw.value.func.id == "modo_local_enabled"


# ---------------------------------------------------------------------------
# Censo: quién arma «Modo local» del pedido
# ---------------------------------------------------------------------------


def _modulos_que_arman() -> set[str]:
    encontrados: set[str] = set()
    for ruta in sorted((RAIZ / "sky_claw").rglob("*.py")):
        relativa = ruta.relative_to(RAIZ).as_posix()
        if relativa == "sky_claw/app/security/modo_local_del_pedido.py":
            continue
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Call):
                nombre = getattr(nodo.func, "id", None) or getattr(nodo.func, "attr", None)
                if nombre == "modo_local_del_pedido":
                    encontrados.add(relativa)
            if isinstance(nodo, ast.Attribute) and nodo.attr == "_pedido_local_con_modo_local":
                encontrados.add(relativa)
            if isinstance(nodo, ast.Name) and nodo.id == "_pedido_local_con_modo_local":
                encontrados.add(relativa)
    return encontrados


def test_solo_el_chat_de_la_gui_arma_modo_local_del_pedido() -> None:
    """Telegram, ``/api/chat``, la CLI y el puente de frontend NO lo arman: un armador nuevo rompe el ancla."""
    assert _modulos_que_arman() == {"sky_claw/app/web/app.py"}
