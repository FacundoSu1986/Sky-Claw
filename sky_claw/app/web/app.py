"""Sky-Claw aiohttp service: chat API for the NiceGUI Forge interface.

After the GUI refactor (purge of legacy dual-state), this module no
longer serves the setup wizard or the legacy SPA — those flows are
handled exclusively by the NiceGUI Forge interface.  What remains:

* ``POST /api/chat`` — text chat against the LLM router.
* ``GET /ws/ui`` — GUI↔daemon chat WebSocket.

The module supports lazy initialisation: ``router`` may be ``None``
during boot and is populated once the GUI wizard completes the user's
configuration.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import pathlib
import sys
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Final

import aiohttp
from aiohttp import web

from sky_claw.app.agent.nueva_charla import AVISO_NO_SE_PUDO_BORRAR
from sky_claw.app.security.modo_local_del_pedido import modo_local_del_pedido, origen_chat_gui
from sky_claw.logging_config import correlation_id_var

if TYPE_CHECKING:
    from sky_claw.app.agent.router import LLMRouter
    from sky_claw.app.security.auth_token_manager import AuthTokenManager

logger = logging.getLogger(__name__)


def _get_exe_dir() -> pathlib.Path:
    """Directory where the .exe lives (or CWD for normal Python)."""
    if getattr(sys, "frozen", False):
        return pathlib.Path(sys.executable).parent
    return pathlib.Path.cwd()


_CONFIG_PATH = _get_exe_dir() / "sky_claw_config.json"

# Tope de espera al cerrar cada socket /ws/ui durante la rotación del token
# (mismo valor que usaba el ops-hub eliminado en #219).
ROTATION_CLOSE_TIMEOUT_SECONDS: Final[float] = 5.0


_AVISO_SIN_CONFIGURAR: Final[str] = "⚠️ Sky-Claw no está configurado todavía. Completá el setup wizard."


def _dev_no_auth_enabled() -> bool:
    """El bypass de auth de desarrollo (``SKY_CLAW_DEV_NO_AUTH``) SOLO aplica al
    ejecutar desde fuente.

    En un binario empaquetado (``sys.frozen``) se ignora incondicionalmente: un
    .exe distribuido nunca debe poder desactivar la autenticación vía variable
    de entorno, aunque el usuario —o un atacante con acceso al entorno— la fije.
    Sin este guard, ``SKY_CLAW_DEV_NO_AUTH=1`` abría /api/chat y /ws/ui en el
    release público (ZAi S2 [ALTO]).
    """
    if getattr(sys, "frozen", False):
        return False
    return os.environ.get("SKY_CLAW_DEV_NO_AUTH") == "1"


def _normalize_chat_text(value: object) -> str | None:
    """Normaliza texto externo sin convertir valores de otros tipos.

    HTTP y WebSocket comparten esta frontera de entrada para que números,
    listas, objetos o ``null`` nunca se conviertan accidentalmente en prompts
    válidos.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


class WebApp:
    """Lightweight chat aiohttp service for the NiceGUI Forge interface.

    Args:
        router: The LLM router to delegate chat messages to.  May be
            ``None`` until the NiceGUI wizard completes initialisation.
        session: An ``aiohttp.ClientSession`` for outbound calls.
        config_path: Reserved for callers that need a config path during
            construction (kept for backward compatibility with tests).
        auth_manager: When provided, ``/api/chat`` requires a valid
            Bearer token issued by the manager.
    """

    def __init__(
        self,
        router: LLMRouter | None,
        session: aiohttp.ClientSession,
        config_path: pathlib.Path | None = None,
        auth_manager: AuthTokenManager | None = None,
    ) -> None:
        self._router = router
        self._session = session
        self._chat_id = "web-session"
        self._config_path = config_path or _CONFIG_PATH
        self._auth_manager = auth_manager
        # Sockets /ws/ui vivos: la rotación del token debe poder cerrarlos —
        # el token se valida solo en el handshake, así que sin este registro
        # un socket viejo sobreviviría a la rotación (tanda 6 #219).
        self._ws_ui_clients: set[web.WebSocketResponse] = set()
        self._ws_ui_lock = asyncio.Lock()
        self._token_rotating = False
        # Código/mensaje para un handshake que corre la carrera contra
        # ``_close_ws_ui_clients`` (rotación o apagado): default = rotación,
        # que es el único caller hasta que algo más setee ``_token_rotating``.
        self._ws_ui_reject_code: int = aiohttp.WSCloseCode.POLICY_VIOLATION
        self._ws_ui_reject_message: bytes = b"Token rotation in progress -- reconnect shortly"

    @web.middleware
    async def _correlation_middleware(
        self,
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        """Set a unique correlation ID for each web request."""
        corr_id = request.headers.get("X-Correlation-ID", str(uuid.uuid4()))
        try:
            uuid.UUID(corr_id)
        except ValueError:
            corr_id = str(uuid.uuid4())
        token = correlation_id_var.set(corr_id)
        try:
            return await handler(request)
        finally:
            correlation_id_var.reset(token)

    @web.middleware
    async def _chat_auth_middleware(
        self,
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        """Require a Bearer token on ``/api/chat`` — fail-closed when no auth_manager."""
        if request.path == "/api/chat":
            if self._auth_manager is None:
                if _dev_no_auth_enabled():
                    logger.warning("SKY_CLAW_DEV_NO_AUTH active — /api/chat auth bypassed (dev mode only)")
                    return await handler(request)
                logger.error("/api/chat blocked: auth_manager not configured (fail-closed)")
                return web.Response(status=401, text="Unauthorized")
            auth_header = request.headers.get("Authorization", "")
            if not auth_header.startswith("Bearer "):
                return web.Response(status=401, text="Unauthorized")
            token = auth_header[len("Bearer ") :]
            if not self._auth_manager.validate(token):
                logger.warning("Invalid auth token on /api/chat from %s", request.remote)
                return web.Response(status=401, text="Unauthorized")
        return await handler(request)

    def create_app(self) -> web.Application:
        """Build and return the aiohttp Application."""
        app = web.Application(
            middlewares=[
                self._correlation_middleware,
                self._chat_auth_middleware,
            ]
        )
        app.router.add_post("/api/chat", self._handle_chat)
        app.router.add_get("/ws/ui", self._handle_ws_ui)

        if self._auth_manager is not None:
            self._auth_manager.register_rotation_callback(self.close_all_ws_ui_clients)

        # P1-4: aiohttp NO cierra los WebSockets en ``cleanup()`` — espera a que
        # los handlers terminen, y el de /ws/ui vive en su ``async for``. Sin
        # este hook, ``runner.cleanup()`` se bloquea hasta agotar su timeout de
        # apagado con el proceso reteniendo el 8765.
        app.on_shutdown.append(self.close_all_ws_ui_clients_on_shutdown)

        return app

    async def close_all_ws_ui_clients(self) -> None:
        """Cierra todo socket /ws/ui activo con POLICY_VIOLATION (rotación de token).

        1008 y no 4001: el 4001 cuenta para el lockout de auth del cliente GUI
        (``agent_communication._AUTH_REJECTION_CLOSE_CODES``) y una rotación no
        es un rechazo de credenciales — el cliente debe releer el token y
        reconectar.

        ``_token_rotating`` se setea dentro del lock antes de vaciar el set:
        un handler concurrente que tome el lock después ve el flag y rechaza
        la conexión en vez de sobrevivir silenciosamente a la ventana de
        rotación (carrera señalada en el review de #104 del handler viejo).
        """
        await self._close_ws_ui_clients(
            code=aiohttp.WSCloseCode.POLICY_VIOLATION,
            message=b"Token rotated -- reconnect required",
            motivo="rotación de token",
            reabrir=True,
        )

    async def close_all_ws_ui_clients_on_shutdown(self, _app: web.Application | None = None) -> None:
        """P1-4: cierra todo socket /ws/ui al apagar el server (hook ``on_shutdown``).

        ``GOING_AWAY`` (1001) y NO ``POLICY_VIOLATION``: el 1008 le dice al
        cliente que relea el token y reconecte, que es correcto al rotar y
        desastroso al apagar — una tormenta de reintentos contra un server que
        se está muriendo.

        ``reabrir=False`` deja la puerta cerrada a handshakes nuevos: a
        diferencia de la rotación, acá no hay un "después" en el que aceptar
        conexiones.

        Acepta el ``app`` que aiohttp pasa a las señales y lo ignora.
        """
        await self._close_ws_ui_clients(
            code=aiohttp.WSCloseCode.GOING_AWAY,
            message=b"Server shutting down",
            motivo="apagado del server",
            reabrir=False,
        )

    async def _close_ws_ui_clients(self, *, code: int, message: bytes, motivo: str, reabrir: bool) -> None:
        """Cierra los /ws/ui vivos. Compartido por rotación y apagado.

        ``_token_rotating`` actúa acá como "no aceptar handshakes nuevos": la
        rotación lo baja al terminar (``reabrir=True``), el apagado lo deja
        arriba. ``_ws_ui_reject_code``/``_ws_ui_reject_message`` viajan con él
        para que un handshake que corra la carrera contra ESTA llamada (no
        contra la rotación) reciba el código de cierre correcto — antes
        estaba hardcodeado a ``POLICY_VIOLATION`` en ``_handle_ws_ui``, así
        que un handshake que corría contra un apagado igual recibía "reconectá
        pronto" en vez de "adiós".

        Los sockets ``stale`` se cierran CONCURRENTEMENTE: cerrarlos uno por
        uno con su propio ``wait_for`` secuencial significa que N clientes
        colgados multiplican el tiempo total por N × timeout — el apagado
        seguía siendo efectivamente ilimitado con varios clientes sin ACKear
        a la vez, aunque cada cierre individual esté acotado.
        """
        async with self._ws_ui_lock:
            self._token_rotating = True
            self._ws_ui_reject_code = code
            self._ws_ui_reject_message = message
            stale = list(self._ws_ui_clients)
            self._ws_ui_clients.clear()

        async def _cerrar_uno(ws: web.WebSocketResponse) -> None:
            try:
                await asyncio.wait_for(
                    ws.close(code=code, message=message),
                    timeout=ROTATION_CLOSE_TIMEOUT_SECONDS,
                )
            except (TimeoutError, ConnectionResetError, OSError, RuntimeError) as exc:
                logger.warning("/ws/ui close durante %s falló: %s", motivo, exc)

        try:
            await asyncio.gather(*(_cerrar_uno(ws) for ws in stale))
        finally:
            if reabrir:
                async with self._ws_ui_lock:
                    self._token_rotating = False
        logger.info("Cerrados %d socket(s) /ws/ui por %s.", len(stale), motivo)

    def _validate_ws_auth(self, request: web.Request) -> bool:
        """X-Auth-Token check for /ws/ui (fail-closed when no auth_manager)."""
        if self._auth_manager is None:
            if _dev_no_auth_enabled():
                logger.warning("SKY_CLAW_DEV_NO_AUTH active — /ws/ui auth bypassed (dev mode only)")
                return True
            logger.error("/ws/ui auth rejected: auth_manager not configured (fail-closed)")
            return False
        token = request.headers.get("X-Auth-Token", "")
        if not token:
            return False
        return self._auth_manager.validate(token)

    async def _handle_ws_ui(self, request: web.Request) -> web.WebSocketResponse:
        """GUI↔daemon chat WebSocket at /ws/ui (Q&A: command/chat -> LLMRouter)."""
        if not self._validate_ws_auth(request):
            logger.warning("/ws/ui auth rejected (remote=%s)", request.remote)
            # The upgrade is still required: the GUI client only recognises an
            # auth rejection via the WS close code 4001 (mirrors the ops-hub
            # handler, which likewise upgrades then closes with a WS code).
            ws_reject = web.WebSocketResponse()
            await ws_reject.prepare(request)
            await ws_reject.close(code=4001, message=b"Authentication required")
            return ws_reject
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        rotating = False
        async with self._ws_ui_lock:
            if self._token_rotating:
                # Rechazo en curso (rotación o apagado): admitirlo dejaría vivo
                # un socket con el token viejo, o vivo contra un server que se
                # está muriendo. El código de cierre viaja con el flag —no
                # hardcodeado— para que un handshake que corra la carrera
                # contra un APAGADO reciba GOING_AWAY y no el POLICY_VIOLATION
                # de la rotación.
                rotating = True
                reject_code = self._ws_ui_reject_code
                reject_message = self._ws_ui_reject_message
            elif not self._validate_ws_auth(request):
                # SEC-13: el token validó antes de ``await ws.prepare(request)``, pero la
                # rotación completa ocurrió mientras ``prepare`` estaba suspendido y ya
                # bajó ``_token_rotating`` a ``False``. Revalidar bajo el lock evita
                # admitir el token revocado y cierra con 1008 (no 4001) para reconectar.
                rotating = True
                reject_code = aiohttp.WSCloseCode.POLICY_VIOLATION
                reject_message = b"Token rotated -- reconnect required"
            else:
                self._ws_ui_clients.add(ws)
        if rotating:
            # El close corre FUERA del lock: si el cliente no ACKea el close
            # frame (timeout ~10s de aiohttp), sostener el lock acá bloquearía
            # el finally de close_all_ws_ui_clients, otros handshakes
            # concurrentes y los discards del set (un solo cliente colgado
            # congelaría toda la cola).
            await ws.close(code=reject_code, message=reject_message)
            return ws
        try:
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    await self._handle_ws_ui_message(ws, msg.data)
                elif msg.type == aiohttp.WSMsgType.ERROR:
                    logger.warning("/ws/ui socket error: %s", ws.exception())
        finally:
            async with self._ws_ui_lock:
                self._ws_ui_clients.discard(ws)
        return ws

    async def _handle_ws_ui_message(self, ws: web.WebSocketResponse, raw: str) -> None:
        """Handle one text frame: route command/chat to the LLM router; command/new_chat empieza otra charla."""
        try:
            data = json.loads(raw)
        except ValueError:  # JSONDecodeError es subclase de ValueError
            await ws.send_json({"type": "response", "payload": {"response": "⚠️ Invalid chat frame."}})
            return
        if not isinstance(data, dict):
            await ws.send_json({"type": "response", "payload": {"response": "⚠️ Invalid chat frame."}})
            return
        if data.get("type") == "command" and data.get("command") == "new_chat":
            await self._handle_new_chat(ws)
            return
        if not (data.get("type") == "command" and data.get("command") == "chat"):
            return  # YAGNI: non-chat commands ignored gracefully (future agentic phase)

        payload = data.get("payload")
        if not isinstance(payload, dict):
            await ws.send_json({"type": "response", "payload": {"response": "⚠️ Invalid chat message."}})
            return

        raw_text = payload.get("text", "")
        text = _normalize_chat_text(raw_text)
        if text is None:
            message = "⚠️ Empty message." if isinstance(raw_text, str) else "⚠️ Invalid chat message."
            await ws.send_json({"type": "response", "payload": {"response": message}})
            return
        if self._router is None:
            await ws.send_json({"type": "response", "payload": {"response": _AVISO_SIN_CONFIGURAR}})
            return
        try:
            # «Modo local», solo en la PC: el chat de la GUI manda su toggle en el frame y se arma SOLO
            # para este turno. ``/api/chat`` no lo arma nunca (sigue preguntando), ni Telegram.
            with origen_chat_gui(), modo_local_del_pedido(payload.get("modo_local")):
                response = await self._router.chat(text, self._session, chat_id=self._chat_id)
        except Exception as exc:  # never crash the socket; don't leak internals to the client
            logger.exception("/ws/ui chat failed: %s", exc)
            await ws.send_json(
                {
                    "type": "response",
                    "payload": {"response": "⚠️ Error del Agente. Consulta los logs del servidor."},
                }
            )
            return
        await ws.send_json({"type": "response", "payload": {"response": response}})

    async def _handle_new_chat(self, ws: web.WebSocketResponse) -> None:
        """Borra la charla de la ventana y lo confirma con ``chat_reset``; si no pudo, contesta un aviso."""
        if self._router is None:
            await ws.send_json({"type": "response", "payload": {"response": _AVISO_SIN_CONFIGURAR}})
            return
        try:
            await self._router.nueva_charla(self._chat_id)
        except Exception as exc:  # igual que el chat: no se corta el socket ni se filtra el detalle
            logger.exception("/ws/ui no pudo empezar una charla nueva: %s", exc)
            await ws.send_json({"type": "response", "payload": {"response": AVISO_NO_SE_PUDO_BORRAR}})
            return
        await ws.send_json({"type": "chat_reset", "payload": {}})

    async def _handle_chat(self, request: web.Request) -> web.Response:
        """Process a chat message and return the assistant's response.

        Returns 503 when the router is not yet initialised (the GUI
        wizard has not been completed).
        """
        if self._router is None:
            return web.json_response(
                {"error": "Sky-Claw no está configurado todavía. Completá el setup wizard primero."},
                status=503,
            )

        try:
            data: Any = await request.json()
        except ValueError:
            # Cubre json.JSONDecodeError y UnicodeDecodeError (charset inválido):
            # ambas derivan de ValueError. TypeError no es alcanzable acá porque
            # aiohttp Request.text() siempre devuelve str antes del loads.
            return web.json_response({"error": "Invalid JSON"}, status=400)

        if not isinstance(data, dict):
            return web.json_response({"error": "Invalid chat payload"}, status=400)

        raw_message = data.get("message", "")
        message = _normalize_chat_text(raw_message)
        if message is None:
            error = "Empty message" if isinstance(raw_message, str) else "Invalid message"
            return web.json_response({"error": error}, status=400)

        try:
            response = await self._router.chat(message, self._session, chat_id=self._chat_id)
            return web.json_response({"response": response})
        except Exception as exc:
            logger.exception("Chat error: %s", exc)
            return web.json_response(
                {"error": "Error del Agente. Consulta los logs del servidor."},
                status=500,
            )
