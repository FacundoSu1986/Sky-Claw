from __future__ import annotations

import argparse
import ast
import asyncio
import hashlib
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from sky_claw.app.comms.telegram import TelegramWebhook, parse_hitl_callback_data
from sky_claw.app.comms.telegram_sender import TelegramMessage
from sky_claw.app.security.hitl import Decision
from sky_claw.app.security.hitl import HITLGuard as RealHITLGuard
from sky_claw.app_context import AppContext


class _StopAfterHITLError(RuntimeError):
    pass


async def _build_productive_hitl(
    tmp_path: Path,
) -> tuple[AppContext, RealHITLGuard, MagicMock, asyncio.Event]:
    args = argparse.Namespace(
        db_path=str(tmp_path / "test.db"),
        mo2_root=tmp_path / "MO2",
        staging_dir=tmp_path / "staging",
        provider="ollama",
        operator_chat_id=123,
        loot_exe=None,
        install_dir=None,
        mode="cli",
    )
    args.mo2_root.mkdir()
    args.staging_dir.mkdir()
    ctx = AppContext(args)
    ctx.config_path = tmp_path / "config.toml"
    ctx._resolve_config_path = MagicMock()
    ctx._migrate_legacy_json = MagicMock()
    ctx.lifecycle.initialize = AsyncMock()
    ctx.lifecycle.close = AsyncMock()
    ctx.network.initialize = AsyncMock()
    ctx.network.close = AsyncMock()
    ctx.network.gateway = MagicMock()
    ctx.network.session = MagicMock(spec=aiohttp.ClientSession)
    ctx.database.initialize = AsyncMock()
    ctx.database.close = AsyncMock()
    ctx.database.registry = MagicMock()
    ctx.database.registry.is_empty = AsyncMock(return_value=False)

    local_cfg = MagicMock(
        mo2_root=str(args.mo2_root),
        skyrim_path=str(tmp_path),
        llm_provider="ollama",
        ollama_api_key="",
        ollama_model="",
        llm_api_key="",
        nexus_api_key="",
        telegram_bot_token="bot-token",
        telegram_chat_id="",
        loot_exe="",
        xedit_exe="",
        pandora_exe="",
        bodyslide_exe="",
        install_dir="",
        allowed_tools=None,
    )
    sender = MagicMock()
    sender.answer_callback_query = AsyncMock()
    sender.edit_message = AsyncMock()
    sent = asyncio.Event()

    async def send_message(*_args: object, **_kwargs: object) -> TelegramMessage:
        sent.set()
        return TelegramMessage(chat_id=123, message_id=77)

    sender.send = AsyncMock(side_effect=send_message)
    captured: dict[str, object] = {}

    def make_hitl(**kwargs: object) -> RealHITLGuard:
        hitl = RealHITLGuard(**kwargs)
        captured["hitl"] = hitl
        return hitl

    patches = [
        patch("sky_claw.app_context.Config", return_value=local_cfg),
        patch("sky_claw.app_context.MO2Controller"),
        patch("sky_claw.app_context.MasterlistClient"),
        patch("sky_claw.app_context.TelegramSender", return_value=sender),
        patch("sky_claw.app_context.HITLGuard", side_effect=make_hitl),
        patch("sky_claw.app_context.configure_tracing", side_effect=_StopAfterHITLError("captured")),
        patch("sky_claw.app.security.governance.GovernanceManager"),
    ]
    with ExitStack() as stack:
        for active_patch in patches:
            stack.enter_context(active_patch)
        with pytest.raises(_StopAfterHITLError):
            await ctx.start_full()

    hitl = captured["hitl"]
    assert isinstance(hitl, RealHITLGuard)
    return ctx, hitl, sender, sent


async def test_aprobacion_remota_de_xedit_con_gui_abierta(tmp_path: Path) -> None:
    """El puente GUI conserva el aviso con botones y la respuesta del operador de Telegram."""
    from sky_claw.app.gui._bootloader import _install_gui_hitl_bridge
    from sky_claw.app.gui.controllers.ritual_runner import resolve_pending_hitl
    from sky_claw.app.gui.state.reactive_store import ReactiveStore

    ctx, guard, sender, sent = await _build_productive_hitl(tmp_path)
    ctx.hitl = guard
    store = ReactiveStore()
    _install_gui_hitl_bridge(ctx, store)
    pendiente = asyncio.create_task(
        guard.request_approval(request_id="remoto", category="xedit_bridge_write", detail="Prueba.esp", timeout=3)
    )
    try:
        await asyncio.wait_for(sent.wait(), timeout=2)
        assert resolve_pending_hitl(store, "otra") is None
        sender.send.assert_awaited_once()
        mensaje = sender.send.await_args
        assert mensaje.args[0] == 123 and "Prueba.esp" in mensaje.args[1]
        botones = mensaje.kwargs["reply_markup"]["inline_keyboard"][0]
        datos = botones[1]["callback_data"]
        parsed = parse_hitl_callback_data(datos)
        assert parsed is not None and parsed[0] == "deny"
        assert await ctx.telegram_hitl_registry.resolve_token(parsed[1]) == "remoto"
        webhook = TelegramWebhook(
            router=MagicMock(),
            sender=sender,
            session=ctx.network.session,
            hitl=guard,
            authorized_user_id=123,
            hitl_registry=ctx.telegram_hitl_registry,
        )
        await webhook.process_update(
            {
                "update_id": 1,
                "callback_query": {
                    "id": "xedit",
                    "from": {"id": 123},
                    "message": {"chat": {"id": 123}, "message_id": 77},
                    "data": datos,
                },
            }
        )
        assert await pendiente is Decision.DENIED
        assert await ctx.telegram_hitl_registry.resolve_token(parsed[1]) is None
    finally:
        pendiente.cancel()
        await asyncio.gather(pendiente, return_exceptions=True)


@pytest.mark.asyncio
async def test_id_largo_no_rompe_sendmessage_y_resuelve_id_integro(tmp_path: Path) -> None:
    ctx, hitl, sender, sent = await _build_productive_hitl(tmp_path)
    request_id = "request-" + ("á秘密/" * 1200)
    hitl_respond = AsyncMock(wraps=hitl.respond)
    hitl.respond = hitl_respond
    pending = asyncio.create_task(hitl.request_approval(request_id=request_id, reason="long id"))

    await asyncio.wait_for(sent.wait(), timeout=1)
    assert sender.send.await_count == 1
    sent_args = sender.send.await_args
    assert sent_args is not None
    visible_text = sent_args.args[1]
    assert len(visible_text.encode("utf-8")) < 4096
    assert request_id not in visible_text
    assert "sha256:" in visible_text
    assert hashlib.sha256(request_id.encode("utf-8")).hexdigest()[:12] in visible_text

    reply_markup = sent_args.kwargs["reply_markup"]
    callback_data = reply_markup["inline_keyboard"][0][0]["callback_data"]
    parsed = parse_hitl_callback_data(callback_data)
    assert parsed is not None
    action, token = parsed
    assert action == "approve"
    assert await ctx.telegram_hitl_registry.resolve_token(token) == request_id

    webhook = TelegramWebhook(
        router=MagicMock(),
        sender=sender,
        session=ctx.network.session,
        hitl=hitl,
        authorized_user_id=123,
        hitl_registry=ctx.telegram_hitl_registry,
    )
    await webhook.process_update(
        {
            "update_id": 1,
            "callback_query": {
                "id": "callback-long-id",
                "from": {"id": 123},
                "message": {"chat": {"id": 123}, "message_id": 77},
                "data": callback_data,
            },
        }
    )

    assert await pending is Decision.APPROVED
    hitl_respond.assert_awaited_once_with(request_id, True)
    assert sender.edit_message.await_count == 1
    assert await ctx.telegram_hitl_registry.resolve_token(token) is None


@pytest.mark.asyncio
async def test_fallo_real_de_sendmessage_libera_token_y_falla_cerrado(tmp_path: Path) -> None:
    ctx, hitl, sender, _sent = await _build_productive_hitl(tmp_path)
    sender.send = AsyncMock(side_effect=RuntimeError("sendMessage unavailable"))

    decision = await hitl.request_approval(request_id="request-send-failure", reason="send failure")

    assert decision is Decision.TIMEOUT
    assert len(ctx.telegram_hitl_registry) == 0
    assert await ctx.telegram_hitl_registry.token_for_request("request-send-failure") is None


@pytest.mark.asyncio
async def test_cancelacion_entre_send_y_register_invalida_prompt_productivo(tmp_path: Path) -> None:
    ctx, hitl, sender, sent = await _build_productive_hitl(tmp_path)
    request_id = "request-cancel-race"
    original_terminal_decision = hitl.terminal_decision
    terminal_decision_blocked = asyncio.Event()
    terminal_decision_calls = 0

    async def terminal_decision_with_gate(current_request_id: str):
        nonlocal terminal_decision_calls
        terminal_decision_calls += 1
        decision = await original_terminal_decision(current_request_id)
        if terminal_decision_calls == 2:
            terminal_decision_blocked.set()
            await asyncio.Event().wait()
        return decision

    hitl.terminal_decision = terminal_decision_with_gate
    pending = asyncio.create_task(hitl.request_approval(request_id=request_id, reason="cancel race"))

    await asyncio.wait_for(sent.wait(), timeout=1)
    token = await ctx.telegram_hitl_registry.token_for_request(request_id)
    assert token is not None
    await asyncio.wait_for(terminal_decision_blocked.wait(), timeout=1)

    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending

    sender.edit_message.assert_awaited_once_with(
        123,
        77,
        "⚠️ Solicitud no accionable",
        reply_markup=None,
    )
    assert await ctx.telegram_hitl_registry.resolve_token(token) is None
    assert await ctx.telegram_hitl_registry.get(request_id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("approved", "expected_decision", "expected_text"),
    [
        (True, Decision.APPROVED, "✅ Solicitud aprobada"),
        (False, Decision.DENIED, "❌ Solicitud denegada"),
    ],
)
async def test_decision_externa_durante_send_preserva_presentacion_terminal(
    tmp_path: Path,
    approved: bool,
    expected_decision: Decision,
    expected_text: str,
) -> None:
    ctx, hitl, sender, sent = await _build_productive_hitl(tmp_path)
    request_id = "request-external-during-send"
    send_release = asyncio.Event()

    async def blocked_send(*_args: object, **_kwargs: object) -> TelegramMessage:
        sent.set()
        await send_release.wait()
        return TelegramMessage(chat_id=123, message_id=77)

    sender.send = AsyncMock(side_effect=blocked_send)
    pending = asyncio.create_task(hitl.request_approval(request_id=request_id, reason="external race"))

    await asyncio.wait_for(sent.wait(), timeout=1)
    token = await ctx.telegram_hitl_registry.token_for_request(request_id)
    assert token is not None
    assert await hitl.respond(request_id, approved) is True
    assert await hitl.terminal_decision(request_id) is expected_decision

    send_release.set()
    assert await pending is expected_decision

    sender.edit_message.assert_awaited_once_with(123, 77, expected_text, reply_markup=None)
    assert await ctx.telegram_hitl_registry.resolve_token(token) is None
    assert await ctx.telegram_hitl_registry.get(request_id) is None


# ---------------------------------------------------------------------------
# T5-v2.1 — aviso informativo post-final-MATCH del readiness por Telegram
# ---------------------------------------------------------------------------

_MENSAJE_AVISO = "Output verificado contra la raíz administrada: podés continuar con Start."


@pytest.mark.asyncio
async def test_el_aviso_post_final_match_llega_al_chat_del_operador(tmp_path: Path) -> None:
    """Wiring productivo: notice_fn de AppContext entrega el aviso por Telegram.

    El operador que recibe el prompt HITL de readiness debe recibir también el
    aviso informativo posterior al FINAL MATCH. La superficie es notice_fn(str):
    no se fabrica un HITLRequest para un aviso.
    """
    ctx, hitl, sender, _sent = await _build_productive_hitl(tmp_path)
    sender.send = AsyncMock(return_value=TelegramMessage(chat_id=123, message_id=88))

    await hitl.notify_operator(_MENSAJE_AVISO)

    assert sender.send.await_count == 1
    llamada = sender.send.await_args
    assert llamada.args[0] == 123
    assert llamada.args[1] == _MENSAJE_AVISO
    # Aviso informativo: sin teclado de decisión y sin tocar el registry HITL.
    assert llamada.kwargs.get("reply_markup") is None
    assert len(ctx.telegram_hitl_registry) == 0


@pytest.mark.asyncio
async def test_fallo_de_telegram_en_el_aviso_no_gatea(tmp_path: Path) -> None:
    """Best-effort: un Telegram caído no convierte un MATCH verificado en fallo."""
    ctx, hitl, sender, _sent = await _build_productive_hitl(tmp_path)
    sender.send = AsyncMock(side_effect=RuntimeError("Telegram is down"))

    # No debe lanzar: la corrida ya pasó los dos gates.
    await hitl.notify_operator(_MENSAJE_AVISO)


@pytest.mark.asyncio
async def test_prompt_aprobado_y_luego_aviso_al_mismo_chat(tmp_path: Path) -> None:
    """Demo del flujo completo: prompt Telegram → APPROVED → aviso informativo Telegram."""
    ctx, hitl, sender, sent = await _build_productive_hitl(tmp_path)

    pendiente = asyncio.create_task(hitl.request_approval(request_id="request-readiness", reason="readiness DynDOLOD"))
    await asyncio.wait_for(sent.wait(), timeout=1)
    prompt = sender.send.await_args
    assert prompt.args[0] == 123
    assert "Se requiere aprobación HITL" in prompt.args[1]
    assert "reply_markup" in prompt.kwargs  # el prompt viaja con botones de decisión

    assert await hitl.respond("request-readiness", True) is True
    assert await pendiente is Decision.APPROVED

    await hitl.notify_operator(_MENSAJE_AVISO)
    assert sender.send.await_count == 2
    aviso = sender.send.call_args_list[1]
    assert aviso.args[0] == 123, "el aviso va al MISMO operador que aprobó el prompt"
    assert aviso.args[1] == _MENSAJE_AVISO
    assert aviso.kwargs.get("reply_markup") is None, "el aviso no crea botones ni pendiente"


def test_la_construccion_productiva_del_guard_cablea_notice_fn() -> None:
    """Ancla AST: el HITLGuard productivo de AppContext lleva notice_fn.

    Sin este ancla, un refactor que borre el wiring silencia el aviso
    post-final-MATCH para el operador de Telegram sin que ningún test lo vea —
    el defecto "hermano sin fix" de la clase dominante del repo.
    """
    fuente = (Path(__file__).resolve().parents[1] / "sky_claw" / "app_context.py").read_text(encoding="utf-8")
    construcciones = [
        nodo
        for nodo in ast.walk(ast.parse(fuente))
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == "HITLGuard"
    ]
    assert construcciones, "app_context.py ya no construye el HITLGuard productivo"
    for nodo in construcciones:
        kwargs = {kw.arg for kw in nodo.keywords if kw.arg is not None}
        assert "notice_fn" in kwargs, "el guard productivo quedó sin superficie de avisos de Telegram"


@pytest.mark.asyncio
async def test_el_aviso_viaja_como_texto_plano_aunque_traiga_marcado(tmp_path: Path) -> None:
    """El aviso es texto (paths, mensajes de excepción) y el sender manda HTML por
    defecto: sin escapar, un ``<Error: ...>`` o un ``&`` hacen que Telegram rechace el
    mensaje y el guard se traga el fallo — el operador nunca se entera de cómo
    terminó la corrida (review Codex, PR #740)."""
    ctx, hitl, sender, _sent = await _build_productive_hitl(tmp_path)
    sender.send = AsyncMock(return_value=TelegramMessage(chat_id=123, message_id=89))

    await hitl.notify_operator("❌ Etapa 9 falló: <Error: Assertion failure> en C:\\Mods & Co")

    assert sender.send.await_args.args[1] == "❌ Etapa 9 falló: &lt;Error: Assertion failure&gt; en C:\\Mods &amp; Co"
