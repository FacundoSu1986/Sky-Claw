"""«Nueva charla» en la ventana (#1271): qué se limpia, cuándo y qué pasa si no se pudo.

- *lo que se ve se limpia solo cuando el servidor confirmó el borrado*: la ventana nunca muestra una charla
  vacía mientras el asistente todavía recuerda la anterior;
- *con una respuesta en camino no se borra nada*: esa respuesta aparecería suelta en la charla nueva;
- *escribir el comando y apretar el botón hacen lo mismo*.
"""

from __future__ import annotations

import ast
import pathlib
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.gui import sky_claw_gui
from sky_claw.app.gui.agent_communication import AgentCommunicationClient
from sky_claw.app.gui.controllers.chat_controller import ChatController
from sky_claw.app.gui.gui_event_adapter import EventType, SkyClawEvent
from sky_claw.app.gui.models.app_state import AppState

_GUI = pathlib.Path(sky_claw_gui.__file__)


class _Bus:
    def __init__(self) -> None:
        self.publicados: list[SkyClawEvent] = []
        self.suscriptos: dict[EventType, list] = {}

    def subscribe(self, tipo, callback) -> None:
        self.suscriptos.setdefault(tipo, []).append(callback)

    def publish(self, evento: SkyClawEvent) -> None:
        self.publicados.append(evento)


@pytest.fixture
def ventana(tmp_path: pathlib.Path):
    estado = AppState(config_path=tmp_path / "config.toml")
    estado.add_chat_message("user", "instalá SkyUI")
    estado.add_chat_message("assistant", "Listo")
    cliente = MagicMock()
    cliente.send_new_chat = AsyncMock(return_value=True)
    cliente.send_chat_message = AsyncMock(return_value=True)
    bus = _Bus()
    return ChatController(estado, bus, lambda: cliente), estado, cliente, bus


def _confirmar(controlador: ChatController) -> None:
    controlador.handle_chat_reset(SkyClawEvent(type=EventType.CHAT_RESET, data={}))


async def test_se_limpia_recien_cuando_el_servidor_confirma(ventana) -> None:
    controlador, estado, cliente, bus = ventana

    await controlador.handle_new_chat()
    cliente.send_new_chat.assert_awaited_once_with()
    assert estado.get_message_count() == 2, "sin confirmación no se limpia nada"
    assert estado.is_thinking is True

    _confirmar(controlador)
    assert estado._chat_messages == []
    assert estado.is_thinking is False
    # Es lo que repinta el panel: el store no avisa si el valor no cambia.
    assert [e.data for e in bus.publicados if e.type is EventType.AGENT_STATUS_CHANGE] == [
        {"is_thinking": True},
        {"is_thinking": False},
    ]


async def test_lo_escrito_despues_de_pedirla_queda_en_la_charla_nueva(ventana) -> None:
    controlador, estado, _, _ = ventana
    await controlador.handle_new_chat()
    estado.add_chat_message("user", "hola")
    _confirmar(controlador)
    assert [m["content"] for m in estado._chat_messages] == ["hola"]


@pytest.mark.parametrize("llega", ["la confirmación", "el error de envío"])
async def test_sigue_respondiendo_lo_escrito_mientras_se_esperaba(ventana, llega: str) -> None:
    """«Pensando…» es del mensaje nuevo: si se apagara, otra charla nueva dejaría su respuesta suelta."""
    controlador, estado, cliente, _ = ventana

    async def _con_un_mensaje_en_el_medio() -> bool:
        await controlador.handle_send_message("hola")
        return llega == "la confirmación"

    cliente.send_new_chat = _con_un_mensaje_en_el_medio
    await controlador.handle_new_chat()
    if llega == "la confirmación":
        _confirmar(controlador)
        assert [m["content"] for m in estado._chat_messages] == ["hola"]
    assert estado.is_thinking is True

    controlador.handle_llm_response(SkyClawEvent(type=EventType.LLM_RESPONSE, data={"response": "¡Hola!"}))
    assert estado.is_thinking is False


async def test_lo_que_ya_se_contesto_no_deja_la_ventana_pensando(ventana) -> None:
    """El mensaje del medio no salió y ya mostró su aviso: nadie va a apagar «Pensando…» después."""
    controlador, estado, cliente, _ = ventana
    cliente.send_chat_message = AsyncMock(return_value=False)
    await controlador.handle_new_chat()
    await controlador.handle_send_message("hola")
    estado.add_chat_message("assistant", "⚠️ Daemon offline")
    _confirmar(controlador)
    assert estado.is_thinking is False


async def test_un_mensaje_viejo_sin_contestar_no_deja_la_ventana_pensando(ventana) -> None:
    """Solo cuenta lo escrito mientras se esperaba: lo anterior que quedó sin respuesta ya no la va a tener."""
    controlador, estado, cliente, _ = ventana
    estado.add_chat_message("user", "esto no llegó a salir")
    cliente.send_new_chat = AsyncMock(return_value=False)
    await controlador.handle_new_chat()
    assert estado.is_thinking is False


async def test_con_una_respuesta_en_camino_no_se_borra_nada(ventana) -> None:
    controlador, estado, cliente, _ = ventana
    estado.is_thinking = True
    await controlador.handle_new_chat()
    cliente.send_new_chat.assert_not_awaited()
    assert [m["content"] for m in estado._chat_messages[:2]] == ["instalá SkyUI", "Listo"]
    assert "todavía estaba respondiendo" in estado._chat_messages[2]["content"]
    assert estado.is_thinking is True


@pytest.mark.parametrize("falla", [AsyncMock(return_value=False), AsyncMock(side_effect=OSError("red"))])
async def test_sin_conexion_lo_dice_y_conserva_la_charla(ventana, falla: AsyncMock) -> None:
    controlador, estado, cliente, _ = ventana
    cliente.send_new_chat = falla
    await controlador.handle_new_chat()
    assert estado.get_message_count() == 3
    assert "No pude empezar una charla nueva" in estado._chat_messages[-1]["content"]
    assert estado.is_thinking is False


async def test_escribir_el_comando_es_lo_mismo_que_el_boton(ventana) -> None:
    controlador, estado, cliente, _ = ventana
    await controlador.handle_send_message("/nueva")
    cliente.send_new_chat.assert_awaited_once_with()
    cliente.send_chat_message.assert_not_awaited()
    assert estado.get_message_count() == 2


async def test_el_cliente_manda_el_comando_del_daemon() -> None:
    cliente = AgentCommunicationClient()
    cliente.send_command = AsyncMock(return_value=True)  # type: ignore[method-assign]
    assert await cliente.send_new_chat() is True
    cliente.send_command.assert_awaited_once_with("new_chat")


def test_la_confirmacion_del_daemon_llega_al_controlador(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    bus = _Bus()
    monkeypatch.setattr(sky_claw_gui, "event_bus", bus)
    sky_claw_gui._handle_daemon_message({"type": "chat_reset", "payload": {}})
    assert [e.type for e in bus.publicados] == [EventType.CHAT_RESET]

    controlador = ChatController(AppState(config_path=tmp_path / "c.toml"), bus, MagicMock())
    assert bus.suscriptos[EventType.CHAT_RESET] == [controlador.handle_chat_reset]


def test_el_boton_esta_en_el_panel_y_la_ventana_lo_cablea() -> None:
    """El callback que lee la vista es el mismo que arma ``main_page``; un renombre de un lado rompe acá."""
    vista = (_GUI.parent / "views" / "forge_dashboard.py").read_text(encoding="utf-8")
    panel = next(
        ast.unparse(n) for n in ast.walk(ast.parse(vista)) if isinstance(n, ast.FunctionDef) and n.name == "_asistente"
    )
    assert "Nueva charla" in panel
    assert "'on_new_chat'" in panel
    assert 'callbacks["on_new_chat"]' in _GUI.read_text(encoding="utf-8")
