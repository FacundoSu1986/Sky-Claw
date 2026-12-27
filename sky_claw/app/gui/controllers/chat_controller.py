"""ChatController — gestión del ciclo de vida del chat y procesamiento LLM.

RESTRICCIÓN: CERO NiceGUI. Solo manipula AppState y EventBus.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from sky_claw.app.agent.nueva_charla import (
    AVISO_NO_SE_PUDO_BORRAR,
    COMANDO_NUEVA_CHARLA,
    es_comando_nueva_charla,
)
from sky_claw.app.gui.gui_event_adapter import EventBus, EventType, SkyClawEvent

if TYPE_CHECKING:
    from collections.abc import Callable

    from sky_claw.app.gui.models.app_state import AppState

_logger = logging.getLogger("SkyClaw.ChatController")


class ChatController:
    """
    Gestiona el envío de mensajes, el procesamiento LLM y las respuestas
    del agente. Publica AGENT_STATUS_CHANGE para sincronizar la UI reactiva.

    Dependencias inyectadas:
        app_state:            Estado de dominio puro.
        event_bus:            Bus de eventos Observer.
        agent_client_factory: Callable que retorna AgentCommunicationClient
                              (lazy — evita instanciar fuera del contexto async).
    """

    def __init__(
        self,
        app_state: AppState,
        event_bus: EventBus,
        agent_client_factory: Callable,
    ) -> None:
        self.app_state = app_state
        self.event_bus = event_bus
        self._agent_client_factory = agent_client_factory
        #: Cuántos mensajes se veían al pedir la charla nueva; al confirmarse se van esos y no los de después.
        self._mensajes_a_limpiar: int | None = None
        event_bus.subscribe(EventType.LLM_RESPONSE, self.handle_llm_response)
        event_bus.subscribe(EventType.CHAT_RESET, self.handle_chat_reset)

    # ── Public callbacks — wired to views via DI ───────────────────────────────

    async def handle_send_message(self, message: str, *, modo_local: bool = False) -> None:
        """Recibe el mensaje del usuario desde la vista y lo procesa.

        ``modo_local`` es el toggle de ESTA ventana, leído por la vista al enviar (el único punto con
        contexto de cliente). Viaja con el mensaje hasta el daemon.
        """
        if es_comando_nueva_charla(message):
            await self.handle_new_chat()
            return
        self.app_state.add_chat_message("user", message)
        await self.process_user_message(message, modo_local=modo_local)

    async def handle_new_chat(self) -> None:
        """Pide borrar la charla. Lo que se ve se limpia recién cuando el daemon confirma (``handle_chat_reset``).

        Con una respuesta en camino no se pide: aparecería suelta en la charla nueva. El botón ya está
        deshabilitado en ese caso; esto cubre el comando escrito, y el aviso se ve junto con la respuesta.
        """
        if self.app_state.is_thinking:
            self.app_state.add_chat_message(
                "assistant",
                "⚠️ No empecé una charla nueva porque todavía estaba respondiendo. "
                f"Tocá «Nueva charla» o volvé a escribir {COMANDO_NUEVA_CHARLA}.",
            )
            return
        self._mensajes_a_limpiar = self.app_state.get_message_count()
        self._set_thinking(True)
        try:
            enviado = await self._agent_client_factory().send_new_chat()
        except Exception as exc:
            _logger.error("Error pidiendo una charla nueva al daemon: %s", exc)
            enviado = False
        if not enviado:
            # Lo que el usuario haya escrito mientras esperaba sigue en camino: «Pensando…» es de ese mensaje.
            sigue = self.app_state.falta_responder(self._mensajes_a_limpiar)
            self.app_state.add_chat_message("assistant", AVISO_NO_SE_PUDO_BORRAR)
            self._set_thinking(sigue)

    def prepare_messages_for_view(self, messages: list[dict[str, str]]) -> list[dict[str, Any]]:
        """Convierte formato interno de AppState al formato esperado por la vista."""
        return [
            {
                "content": m.get("content", ""),
                "is_user": m.get("role") == "user",
                "timestamp": m.get("timestamp", "Now"),
            }
            for m in messages
        ]

    # ── Internal logic ─────────────────────────────────────────────────────────

    async def process_user_message(self, message: str, *, modo_local: bool = False) -> None:
        """Envía el mensaje al daemon vía WebSocket (fire-and-forget)."""
        self._set_thinking(True)
        try:
            agent_client = self._agent_client_factory()
            sent = await agent_client.send_chat_message(message, modo_local=modo_local)
            if not sent:
                # Fallback: daemon desconectado — publicar respuesta local
                self.event_bus.publish(
                    SkyClawEvent(
                        type=EventType.LLM_RESPONSE,
                        data={"response": "⚠️ Daemon offline — message queued."},
                        source="ui_fallback",
                    )
                )
                self._set_thinking(False)
        except Exception as exc:
            _logger.error("Error enviando mensaje al daemon: %s", exc)
            self._set_thinking(False)

    def handle_llm_response(self, event: SkyClawEvent) -> None:
        """Almacena la respuesta del LLM en AppState y resetea is_thinking."""
        response = event.data.get("response", event.data.get("text", ""))
        self.app_state.add_chat_message("assistant", response)
        self._set_thinking(False)

    def handle_chat_reset(self, event: SkyClawEvent) -> None:
        """El daemon borró la charla: recién ahora se limpia lo que se ve."""
        self.app_state.clear_chat_messages(self._mensajes_a_limpiar)
        self._mensajes_a_limpiar = None
        # Si quedó algo, se escribió mientras se esperaba esto y puede estar sin contestar.
        self._set_thinking(self.app_state.falta_responder())

    # ── Helpers ────────────────────────────────────────────────────────────────

    def _set_thinking(self, value: bool) -> None:
        """Actualiza AppState y notifica al ViewModel vía EventBus."""
        self.app_state.is_thinking = value
        self.event_bus.publish(
            SkyClawEvent(
                type=EventType.AGENT_STATUS_CHANGE,
                data={"is_thinking": value},
                source="chat_controller",
            )
        )
