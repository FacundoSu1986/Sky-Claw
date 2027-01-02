"""Regresión Lote 4 de seguridad: SEC-07 (anti-reenvío Telegram), SEC-12 (paridad Node) y SEC-13 (rotación WS).

Verifica:
- SEC-07: ``TelegramWebhook`` y ``owner_consent.verificar_identidad_telegram`` rechazan la familia
  completa de señales de reenvío y canal externo (``forward_origin`` Bot API >= 7.0, ``via_bot``,
  ``sender_chat``, ``external_reply``, ``business_connection_id``, ``sender_business_bot`` y los
  campos legacy), incluyendo ``reply_to_message`` directo o anidado y cadenas profundas.
- SEC-07 / SEC-12 (ancla de hermanos): los 3 verificadores Python (``telegram.py``,
  ``owner_consent.py``, ``golden_master_hitl.py``) consumen la fuente única
  ``sky_claw.app.security.telegram_reenvio``, y ``telegram_gateway.js`` declara exactamente la
  misma tupla ordenada ``FORWARD_SIGNAL_KEYS``.
- SEC-13: ``WebApp._handle_ws_ui`` y ``UIBroadcastServer._handler`` revalidan el token bajo el
  lock de registro para que un handshake que validó ``t1`` antes de suspenderse y retomó cuando la
  rotación a ``t2`` ya bajó ``_token_rotating`` a ``False`` sea cerrado con ``1008`` sin quedar en
  el conjunto de clientes activos.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import pathlib
import re
from typing import Any
from unittest import mock

import aiohttp
import pytest

from sky_claw.app.comms.golden_master_hitl import _validar_forma_privada_strict
from sky_claw.app.comms.telegram import TelegramWebhook
from sky_claw.app.comms.ws_daemon import UIBroadcastServer
from sky_claw.app.security.auth_token_manager import AuthTokenManager
from sky_claw.app.web import app as webapp_mod
from sky_claw.app.web.app import WebApp
from sky_claw.local.frozen_runtime.owner_consent import (
    IdentidadPropietarioNoVerificadaError,
    verificar_identidad_telegram,
)

OPERADOR = 123456789
TERCERO = 987654321
RAIZ = pathlib.Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Dobles para Telegram (SEC-07)
# ---------------------------------------------------------------------------


class _RouterDoble:
    def __init__(self) -> None:
        self.llamadas: list[tuple[str, str]] = []

    async def chat(self, texto: str, session: Any, *, chat_id: str = "") -> str:
        self.llamadas.append((texto, chat_id))
        return "ok"


class _SenderDoble:
    def __init__(self) -> None:
        self.enviados: list[tuple[int, str]] = []
        self.callbacks_respondidos: list[tuple[str, str | None]] = []

    async def send(self, chat_id: int, texto: str, **_: Any) -> None:
        self.enviados.append((chat_id, texto))

    async def edit_message(self, *_: Any, **__: Any) -> None:
        return None

    async def answer_callback_query(self, callback_id: str, text: str | None = None, **_: Any) -> None:
        self.callbacks_respondidos.append((callback_id, text))


class _HitlDoble:
    def __init__(self) -> None:
        self.respuestas: list[tuple[str, bool]] = []

    async def respond(self, request_id: str, approved: bool) -> bool:
        self.respuestas.append((request_id, approved))
        return True


def _webhook(
    router: _RouterDoble | None = None,
    hitl: _HitlDoble | None = None,
) -> tuple[TelegramWebhook, _RouterDoble, _SenderDoble]:
    router = router or _RouterDoble()
    sender = _SenderDoble()
    wh = TelegramWebhook(
        router=router,  # type: ignore[arg-type]
        sender=sender,  # type: ignore[arg-type]
        session=None,  # type: ignore[arg-type]
        hitl=hitl,  # type: ignore[arg-type]
        authorized_user_id=OPERADOR,
    )
    return wh, router, sender


def _update_mensaje(*, texto: str = "hola", extra: dict[str, Any] | None = None, update_id: int = 1) -> dict[str, Any]:
    mensaje: dict[str, Any] = {
        "message_id": 10,
        "date": 1_700_000_000,
        "chat": {"id": OPERADOR, "type": "private"},
        "from": {"id": OPERADOR, "is_bot": False, "first_name": "Operador"},
        "text": texto,
    }
    if extra:
        mensaje.update(extra)
    return {"update_id": update_id, "message": mensaje}


async def _procesar_y_drenar(wh: TelegramWebhook, update: dict[str, Any]) -> None:
    await wh.process_update(update)
    tareas = list(wh._tasks)
    if tareas:
        await asyncio.gather(*tareas)


SENALES_REENVIO_O_CANAL: list[tuple[str, dict[str, Any]]] = [
    (
        "forward_origin_user",
        {
            "forward_origin": {
                "type": "user",
                "date": 1_700_000_000,
                "sender_user": {"id": TERCERO, "is_bot": False, "first_name": "Tercero"},
            }
        },
    ),
    (
        "forward_origin_hidden_user",
        {"forward_origin": {"type": "hidden_user", "date": 1_700_000_000, "sender_user_name": "Oculto"}},
    ),
    (
        "forward_origin_channel",
        {
            "forward_origin": {
                "type": "channel",
                "date": 1_700_000_000,
                "chat": {"id": -1001, "type": "channel"},
                "message_id": 5,
            }
        },
    ),
    ("forward_date_legacy", {"forward_date": 1_700_000_000}),
    ("forward_from_legacy", {"forward_from": {"id": TERCERO}}),
    ("forward_from_chat", {"forward_from_chat": {"id": -1001, "type": "channel"}}),
    ("forward_from_message_id", {"forward_from_message_id": 77}),
    ("forward_sender_name", {"forward_sender_name": "Anon"}),
    ("is_automatic_forward", {"is_automatic_forward": True}),
    ("external_reply", {"external_reply": {"origin": {"type": "channel", "date": 1_700_000_000}}}),
    ("sender_chat", {"sender_chat": {"id": -1002, "type": "channel"}}),
    ("business_connection_id", {"business_connection_id": "biz-123"}),
    ("via_bot", {"via_bot": {"id": 555, "is_bot": True, "first_name": "InlineBot"}}),
    ("sender_business_bot", {"sender_business_bot": {"id": 556, "is_bot": True, "first_name": "BizBot"}}),
]


# ---------------------------------------------------------------------------
# SEC-07 — Rechazo uniforme de señales de reenvío y canal externo
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("_nombre", "extra"),
    SENALES_REENVIO_O_CANAL,
    ids=[nombre for nombre, _ in SENALES_REENVIO_O_CANAL],
)
async def test_sec07_telegram_bloquea_mensaje_y_approve_con_senal_de_reenvio(
    _nombre: str,
    extra: dict[str, Any],
) -> None:
    hitl = _HitlDoble()
    wh, router, _sender = _webhook(hitl=hitl)

    up_chat = _update_mensaje(texto="hola", extra=extra, update_id=1)
    assert wh._validate_sender(up_chat["message"]) is False
    await _procesar_y_drenar(wh, up_chat)
    assert router.llamadas == []

    up_hitl = _update_mensaje(texto="/approve req-123", extra=extra, update_id=2)
    await _procesar_y_drenar(wh, up_hitl)
    assert hitl.respuestas == []


@pytest.mark.parametrize(
    ("_nombre", "extra"),
    SENALES_REENVIO_O_CANAL,
    ids=[nombre for nombre, _ in SENALES_REENVIO_O_CANAL],
)
async def test_sec07_telegram_bloquea_reply_directo_y_anidado_a_mensaje_reenviado(
    _nombre: str,
    extra: dict[str, Any],
) -> None:
    hitl = _HitlDoble()
    wh, router, _sender = _webhook(hitl=hitl)

    up_directo = _update_mensaje(
        texto="/approve req-1",
        extra={"reply_to_message": {"message_id": 9, **extra}},
        update_id=10,
    )
    up_anidado = _update_mensaje(
        texto="consulta",
        extra={"reply_to_message": {"message_id": 9, "reply_to_message": {"message_id": 8, **extra}}},
        update_id=11,
    )

    assert wh._validate_sender(up_directo["message"]) is False
    assert wh._validate_sender(up_anidado["message"]) is False
    await _procesar_y_drenar(wh, up_directo)
    await _procesar_y_drenar(wh, up_anidado)
    assert hitl.respuestas == []
    assert router.llamadas == []


async def test_sec07_telegram_permite_reply_limpio_al_mensaje_del_propio_bot() -> None:
    wh, router, _sender = _webhook()
    up = _update_mensaje(
        texto="sí, continuá",
        extra={
            "reply_to_message": {
                "message_id": 5,
                "date": 1_700_000_000,
                "chat": {"id": OPERADOR, "type": "private"},
                "from": {"id": 777777, "is_bot": True, "first_name": "SkyClawBot"},
                "text": "¿Continuamos?",
            }
        },
    )
    assert wh._validate_sender(up["message"]) is True
    await _procesar_y_drenar(wh, up)
    assert router.llamadas == [("sí, continuá", str(OPERADOR))]


async def test_sec07_callback_con_mensaje_asociado_reenviado_es_rechazado() -> None:
    hitl = _HitlDoble()
    wh, _router, sender = _webhook(hitl=hitl)
    callback_update = {
        "update_id": 30,
        "callback_query": {
            "id": "cb-1",
            "from": {"id": OPERADOR, "is_bot": False},
            "data": "hitl:approve:tok-123",
            "message": {
                "message_id": 12,
                "chat": {"id": OPERADOR, "type": "private"},
                "forward_origin": {"type": "user", "date": 1_700_000_000, "sender_user": {"id": TERCERO}},
            },
        },
    }
    await _procesar_y_drenar(wh, callback_update)
    assert hitl.respuestas == []
    assert sender.callbacks_respondidos == [("cb-1", "Unauthorized")]


@pytest.mark.parametrize(
    ("_nombre", "extra"),
    SENALES_REENVIO_O_CANAL,
    ids=[nombre for nombre, _ in SENALES_REENVIO_O_CANAL],
)
def test_sec07_owner_consent_y_golden_master_rechazan_todas_las_senales(
    _nombre: str,
    extra: dict[str, Any],
) -> None:
    up = _update_mensaje(extra=extra)
    with pytest.raises(IdentidadPropietarioNoVerificadaError, match="reenviado"):
        verificar_identidad_telegram(up, operador_configurado=OPERADOR)
    with pytest.raises(IdentidadPropietarioNoVerificadaError):
        _validar_forma_privada_strict(up)

    up_reply = _update_mensaje(extra={"reply_to_message": {"message_id": 9, **extra}})
    with pytest.raises(IdentidadPropietarioNoVerificadaError, match="respuesta cita un mensaje reenviado"):
        verificar_identidad_telegram(up_reply, operador_configurado=OPERADOR)
    with pytest.raises(IdentidadPropietarioNoVerificadaError):
        _validar_forma_privada_strict(up_reply)


def test_sec07_cadena_reply_to_message_profunda_falla_cerrada_sin_recursion_error() -> None:
    actual: dict[str, Any] = {"message_id": 1, "text": "raíz limpia"}
    for i in range(2, 80):
        actual = {"message_id": i, "reply_to_message": actual}
    up = _update_mensaje(extra={"reply_to_message": actual})

    wh, _router, _sender = _webhook()
    assert wh._validate_sender(up["message"]) is False
    with pytest.raises(IdentidadPropietarioNoVerificadaError, match="respuesta cita un mensaje reenviado"):
        verificar_identidad_telegram(up, operador_configurado=OPERADOR)


def test_sec07_sec12_ancla_los_cuatro_hermanos_comparten_la_misma_lista_de_senales() -> None:
    """Los 3 verificadores Python invocan ``telegram_reenvio`` en su función y Node declara la misma tupla."""
    from sky_claw.app.security.telegram_reenvio import CLAVES_SENALES_REENVIO_TELEGRAM

    usos_esperados: tuple[tuple[str, str, tuple[str, ...]], ...] = (
        (
            "sky_claw/app/comms/telegram.py",
            "_validate_sender",
            ("tiene_clave_reenvio_directa", "contiene_senales_de_reenvio_telegram"),
        ),
        (
            "sky_claw/local/frozen_runtime/owner_consent.py",
            "verificar_identidad_telegram",
            ("tiene_clave_reenvio_directa", "contiene_senales_de_reenvio_telegram"),
        ),
        (
            "sky_claw/app/comms/golden_master_hitl.py",
            "_validar_forma_privada_strict",
            ("_contiene_senales_de_reenvio_o_canal",),
        ),
    )
    for rel, nombre_fn, llamadas_requeridas in usos_esperados:
        arbol = ast.parse((RAIZ / rel).read_text(encoding="utf-8"), filename=rel)
        importa = any(
            isinstance(nodo, ast.ImportFrom) and nodo.module == "sky_claw.app.security.telegram_reenvio"
            for nodo in ast.walk(arbol)
        )
        assert importa, f"{rel} no importa la fuente única sky_claw.app.security.telegram_reenvio"
        [nodo_fn] = [
            n for n in ast.walk(arbol) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == nombre_fn
        ]
        nombres_llamados = {
            n.func.id for n in ast.walk(nodo_fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        }
        for requerida in llamadas_requeridas:
            assert requerida in nombres_llamados, f"{rel}:{nombre_fn} no invoca {requerida}"

    fuente_js = (RAIZ / "sky_claw/app/comms/telegram_gateway_node/telegram_gateway.js").read_text(encoding="utf-8")
    coincidencia = re.search(r"FORWARD_SIGNAL_KEYS\s*=\s*Object\.freeze\(\[(.*?)\]\)", fuente_js, re.DOTALL)
    assert coincidencia is not None, "telegram_gateway.js debe declarar FORWARD_SIGNAL_KEYS = Object.freeze([...])"
    claves_js = tuple(re.findall(r"""["']([a-z_]+)["']""", coincidencia.group(1)))
    assert claves_js == CLAVES_SENALES_REENVIO_TELEGRAM


def _arboles_del_producto() -> dict[str, ast.Module]:
    return {
        ruta.relative_to(RAIZ).as_posix(): ast.parse(ruta.read_text(encoding="utf-8"))
        for ruta in sorted((RAIZ / "sky_claw").rglob("*.py"))
    }


def _modulos_con_literal(arboles: dict[str, ast.Module], literales: set[str]) -> set[str]:
    return {
        rel
        for rel, arbol in arboles.items()
        if any(
            isinstance(nodo, ast.Constant) and isinstance(nodo.value, str) and nodo.value in literales
            for nodo in ast.walk(arbol)
        )
    }


def test_ancla_el_censo_de_verificadores_telegram_y_servidores_ws_es_cerrado() -> None:
    """Enumera las dos familias en todo ``sky_claw/``: un miembro nuevo rompe acá hasta que se lo clasifique.

    Las anclas de arriba y abajo miran por nombre a los hermanos conocidos; solas no ven a un
    verificador nuevo con su propia lista de señales ni a un servidor WS nuevo sin revalidación.
    """
    from sky_claw.app.security.telegram_reenvio import CLAVES_SENALES_REENVIO_TELEGRAM

    arboles = _arboles_del_producto()

    # Las señales de reenvío se escriben en un solo módulo Python.
    assert _modulos_con_literal(arboles, set(CLAVES_SENALES_REENVIO_TELEGRAM)) == {
        "sky_claw/app/security/telegram_reenvio.py"
    }
    # Quién interpreta updates crudos de Telegram. ``telegram_polling`` solo filtra por chat y delega en
    # ``TelegramWebhook.process_update``; los otros tres validan con la fuente única.
    assert _modulos_con_literal(arboles, {"callback_query"}) == {
        "sky_claw/app/comms/golden_master_hitl.py",
        "sky_claw/app/comms/telegram.py",
        "sky_claw/app/comms/telegram_polling.py",
        "sky_claw/local/frozen_runtime/owner_consent.py",
    }
    # Quién acepta conexiones WebSocket: los dos que revalidan el token bajo su lock.
    servidores_ws = {
        rel
        for rel, arbol in arboles.items()
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call)
        and ast.unparse(nodo.func).rsplit(".", 1)[-1] in {"WebSocketResponse", "serve", "unix_serve"}
    }
    assert servidores_ws == {"sky_claw/app/comms/ws_daemon.py", "sky_claw/app/web/app.py"}


def test_sec13_ancla_ambos_servidores_ws_revalidan_token_bajo_lock() -> None:
    """Tanto ``WebApp._handle_ws_ui`` como ``UIBroadcastServer._handler`` revalidan el token dentro de su ``async with``."""
    objetivos = (
        ("sky_claw/app/web/app.py", "_handle_ws_ui", "_ws_ui_lock", "_validate_ws_auth"),
        ("sky_claw/app/comms/ws_daemon.py", "_handler", "_clients_lock", "validate"),
    )
    for rel, nombre_fn, attr_lock, attr_validacion in objetivos:
        arbol = ast.parse((RAIZ / rel).read_text(encoding="utf-8"), filename=rel)
        [nodo_fn] = [n for n in ast.walk(arbol) if isinstance(n, ast.AsyncFunctionDef) and n.name == nombre_fn]
        bloques_lock = [
            bloque
            for bloque in ast.walk(nodo_fn)
            if isinstance(bloque, ast.AsyncWith)
            and any(
                isinstance(item.context_expr, ast.Attribute) and item.context_expr.attr == attr_lock
                for item in bloque.items
            )
        ]
        assert bloques_lock, f"{rel}:{nombre_fn} no tiene async with self.{attr_lock}"
        revalida_bajo_lock = any(
            isinstance(llamada, ast.Call)
            and isinstance(llamada.func, ast.Attribute)
            and llamada.func.attr == attr_validacion
            for bloque in bloques_lock
            for llamada in ast.walk(bloque)
        )
        assert revalida_bajo_lock, f"{rel}:{nombre_fn} no revalida ({attr_validacion}) dentro de self.{attr_lock}"


# ---------------------------------------------------------------------------
# SEC-13 — Carrera de rotación de token en /ws/ui y UIBroadcastServer
# ---------------------------------------------------------------------------


class _ReqFalsa:
    def __init__(self, token: str) -> None:
        self.headers = {"X-Auth-Token": token}
        self.remote = "127.0.0.1"


class _FakeAiohttpWS:
    def __init__(self, *, colgar_en_prepare: bool = True) -> None:
        self.colgar_en_prepare = colgar_en_prepare
        self.prepare_started = asyncio.Event()
        self.prepare_release = asyncio.Event()
        self.connected = asyncio.Event()
        self.iterate_release = asyncio.Event()
        self.prepared = False
        self.closed = False
        self.close_code: int | None = None
        self.close_message: bytes | None = None

    async def prepare(self, _request: Any) -> _FakeAiohttpWS:
        self.prepare_started.set()
        if self.colgar_en_prepare:
            await self.prepare_release.wait()
        self.prepared = True
        return self

    def __aiter__(self) -> _FakeAiohttpWS:
        self.connected.set()
        return self

    async def __anext__(self) -> Any:
        await self.iterate_release.wait()
        raise StopAsyncIteration

    async def close(self, *, code: int = 1000, message: bytes = b"") -> bool:
        self.closed = True
        self.close_code = code
        self.close_message = message
        return True


class _FakeWebsocketsConn:
    def __init__(self, token: str) -> None:
        self.request_headers = {"X-Auth-Token": token}
        self.remote_address = ("127.0.0.1", 50000)
        self.connected = asyncio.Event()
        self.iterate_release = asyncio.Event()
        self.closed = False
        self.close_code: int | None = None
        self.close_reason: str = ""
        self.closed_while_locked: bool | None = None
        self._lock_ref: asyncio.Lock | None = None

    def __aiter__(self) -> _FakeWebsocketsConn:
        self.connected.set()
        return self

    async def __anext__(self) -> Any:
        await self.iterate_release.wait()
        raise StopAsyncIteration

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if self._lock_ref is not None:
            self.closed_while_locked = self._lock_ref.locked()
        self.closed = True
        self.close_code = code
        self.close_reason = reason


class _PrimerAccesoGate:
    def __init__(self, inner: asyncio.Lock) -> None:
        self._inner = inner
        self._primero = True
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    def locked(self) -> bool:
        return self._inner.locked()

    async def __aenter__(self) -> Any:
        if self._primero:
            self._primero = False
            self.entered.set()
            await self.release.wait()
        return await self._inner.__aenter__()

    async def __aexit__(self, *exc_info: Any) -> Any:
        return await self._inner.__aexit__(*exc_info)


async def test_sec13_webapp_ws_ui_rechaza_con_1008_si_el_token_roto_durante_prepare(
    tmp_path: pathlib.Path,
) -> None:
    mgr = AuthTokenManager(token_dir=str(tmp_path / "tokens"))
    t1 = mgr.generate()
    app = WebApp(router=None, session=None, auth_manager=mgr)  # type: ignore[arg-type]
    app.create_app()

    ws_viejo = _FakeAiohttpWS(colgar_en_prepare=True)
    with mock.patch.object(webapp_mod.web, "WebSocketResponse", lambda *_a, **_k: ws_viejo):
        tarea = asyncio.create_task(app._handle_ws_ui(_ReqFalsa(t1)))  # type: ignore[arg-type]
        await ws_viejo.prepare_started.wait()

        t2 = mgr.generate()
        await app.close_all_ws_ui_clients()
        assert mgr.validate(t1) is False
        assert mgr.validate(t2) is True
        assert app._token_rotating is False

        ws_viejo.prepare_release.set()
        try:
            await asyncio.wait_for(tarea, timeout=2.0)
        finally:
            ws_viejo.iterate_release.set()
            if not tarea.done():
                with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                    await asyncio.wait_for(tarea, timeout=1.0)

    assert ws_viejo not in app._ws_ui_clients
    assert ws_viejo.closed is True
    assert ws_viejo.close_code == int(aiohttp.WSCloseCode.POLICY_VIOLATION)

    # Control positivo: el cliente que reconecta con t2 entra y queda registrado.
    ws_nuevo = _FakeAiohttpWS(colgar_en_prepare=False)
    with mock.patch.object(webapp_mod.web, "WebSocketResponse", lambda *_a, **_k: ws_nuevo):
        tarea_nueva = asyncio.create_task(app._handle_ws_ui(_ReqFalsa(t2)))  # type: ignore[arg-type]
        await ws_nuevo.connected.wait()
        assert ws_nuevo in app._ws_ui_clients
        assert ws_nuevo.closed is False
        ws_nuevo.iterate_release.set()
        await tarea_nueva
    assert ws_nuevo not in app._ws_ui_clients


async def test_sec13_ui_broadcast_server_rechaza_con_1008_fuera_del_lock_tras_rotar(
    tmp_path: pathlib.Path,
) -> None:
    srv = UIBroadcastServer(port=0)
    mgr = AuthTokenManager(token_dir=str(tmp_path / "tokens"))
    t1 = mgr.generate()
    srv._auth = mgr
    inner_lock = asyncio.Lock()
    gate = _PrimerAccesoGate(inner_lock)
    srv._clients_lock = gate  # type: ignore[assignment]

    ws_viejo = _FakeWebsocketsConn(t1)
    ws_viejo._lock_ref = inner_lock
    tarea = asyncio.create_task(srv._handler(ws_viejo))
    await gate.entered.wait()

    t2 = mgr.generate()
    await srv._close_all_clients()
    assert mgr.validate(t1) is False
    assert mgr.validate(t2) is True
    assert srv._token_rotating is False

    gate.release.set()
    try:
        await asyncio.wait_for(tarea, timeout=2.0)
    finally:
        ws_viejo.iterate_release.set()
        if not tarea.done():
            with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                await asyncio.wait_for(tarea, timeout=1.0)

    assert ws_viejo not in srv._clients
    assert ws_viejo.closed is True
    assert ws_viejo.close_code == 1008
    assert ws_viejo.closed_while_locked is False

    # Control positivo con t2.
    ws_nuevo = _FakeWebsocketsConn(t2)
    tarea_nueva = asyncio.create_task(srv._handler(ws_nuevo))
    await ws_nuevo.connected.wait()
    assert ws_nuevo in srv._clients
    assert ws_nuevo.closed is False
    ws_nuevo.iterate_release.set()
    await tarea_nueva
    assert ws_nuevo not in srv._clients
