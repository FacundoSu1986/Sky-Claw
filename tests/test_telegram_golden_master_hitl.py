"""Pruebas de transporte Telegram HITL para Golden Master (P7-A5 PR 4).

Cubre:
- Tokenización y separación estricta del espacio ``gm:`` frente a ``hitl:`` y al LLM.
- Validación de identidad exclusivamente desde updates crudos de Telegram.
- Rechazo de reenvíos, chats no privados, terceros, replay, doble clic, sesiones expiradas y args arbitrarios.
- Bandera ``EMISION_PRODUCTIVA_HABILITADA = False`` intacta de extremo a extremo.
- Camino autorizado completo en rig aislado Windows/POSIX (con monkeypatch explícito de prueba).
- Coordinador single-flight no bloqueante, seguro ante desconexión, cancelación con worker vivo y shutdown.
- Diagnóstico (``/gm_estado``), reanudación pre-PENDING (``/gm_reanudar``), post-PENDING y abandono (``/gm_abandonar``).
- Fronteras AST de aislamiento respecto a LLM, GUI, tools y ``HITLGuard``, y simetría de los tres llamadores.
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import hashlib
import html
import inspect
import os
import pathlib
import threading
import tomllib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from sky_claw.app.comms.golden_master_hitl import (
    _TELEGRAM_MAX_CHAR_RESUMEN,
    CoordinadorTelegramGoldenMaster,
    EntregaPresentacionError,
    ObjetivoTransicionGoldenMaster,
    _formatear_mensaje_presentacion_desde_pres,
    asegurar_coordinador_golden_master,
    build_gm_callback_data,
    parse_gm_callback_data,
    resolver_objetivo_golden_master_desde_config,
)
from sky_claw.app.comms.telegram import (
    TelegramHITLMessageRegistry,
    TelegramWebhook,
)
from sky_claw.app.comms.telegram_polling import TelegramPolling
from sky_claw.app.comms.telegram_sender import (
    TelegramMessage,
    TelegramRateLimitError,
    TelegramSendError,
    TelegramUploadTimeoutError,
)
from sky_claw.app.security.hitl import HITLGuard
from sky_claw.config import Config
from sky_claw.local.frozen_runtime import approval as approval_module
from sky_claw.local.frozen_runtime import autorizacion_hitl_transicion as hitl_wiring
from sky_claw.local.frozen_runtime import binder_recovery as recovery_module
from sky_claw.local.frozen_runtime import journal as journal_module
from sky_claw.local.frozen_runtime import mo2_ini_escritura, mo2_ini_exclusion
from sky_claw.local.frozen_runtime import owner_consent as owner_consent_module
from sky_claw.local.frozen_runtime import runtime_clone_binder as binder_module
from sky_claw.local.frozen_runtime.approval import (
    ApprovalLifecycle,
    cargar_ledger_aprobacion,
    derivar_autoridad_aprobacion,
)
from sky_claw.local.frozen_runtime.autorizacion_hitl_transicion import (
    EstadoDurable,
    SesionTransicionGoldenMaster,
    diagnosticar_estado_durable,
)
from sky_claw.local.frozen_runtime.binder_preflight import BinderTransitionPolicy
from sky_claw.local.frozen_runtime.effective_runtime.mo2_ini import leer_game_path_de_mo2
from sky_claw.local.frozen_runtime.effective_runtime.models import ObservationState
from sky_claw.local.frozen_runtime.owner_consent import (
    DecisionConsentimiento,
    verificar_identidad_telegram,
)
from sky_claw.local.frozen_runtime.root_lock import LockDisposition, inspect_frozen_runtime_root_lock
from sky_claw.local.frozen_runtime.storage import (
    issuances_state_dir,
    transition_journal_path,
)
from tests._rig_p7_a5 import (
    RigStockManual,
    aplicar_parche_identidad_pe,
    morir_con_el_lock,
    snapshot_sha256_recursivo,
)

RAIZ_REPO = pathlib.Path(__file__).resolve().parents[1]
OPERADOR = 424242
OTRO_USUARIO = 999999
E2E_POSIX_PEDIDO = os.environ.get("SKY_CLAW_PR3_E2E_POSIX") == "1"
SOLO_WINDOWS = pytest.mark.skipif(
    os.name != "nt" and not E2E_POSIX_PEDIDO,
    reason="la mutación real de modorganizer.ini requiere Win32 FILE_SHARE_NONE (o SKY_CLAW_PR3_E2E_POSIX=1)",
)


@pytest.fixture(autouse=True)
def _identidad_pe(monkeypatch: pytest.MonkeyPatch) -> None:
    aplicar_parche_identidad_pe(monkeypatch)


class _ExclusionPosix:
    """Doble POSIX acotado sólo cuando se solicita SKY_CLAW_PR3_E2E_POSIX=1."""

    def __init__(self, ruta: pathlib.Path) -> None:
        self.ruta = pathlib.Path(ruta)
        self._abierta = True
        self.diagnostico = mo2_ini_exclusion.DiagnosticoExclusion(
            estado=mo2_ini_exclusion.EstadoExclusion.ESTABLISHED,
            ruta=self.ruta,
            motivo="doble POSIX de test",
            intentos=0,
        )

    @property
    def autoriza(self) -> bool:
        return self._abierta

    @property
    def estado(self) -> mo2_ini_exclusion.EstadoExclusion:
        return self.diagnostico.estado

    def leer_bytes(self) -> bytes:
        if not self._abierta:
            raise mo2_ini_exclusion.Mo2IniExclusionError("exclusión cerrada")
        return self.ruta.read_bytes()

    def huella(self) -> str:
        return hashlib.sha256(self.leer_bytes()).hexdigest()

    def verificar_huella(self, esperada: str) -> None:
        if self.huella() != esperada:
            raise mo2_ini_exclusion.Mo2IniExclusionError("huella divergente")

    def escribir_bytes(self, datos: bytes, *, al_escribir: object = None) -> None:
        if not self._abierta:
            raise mo2_ini_exclusion.Mo2IniExclusionError("exclusión cerrada")
        if callable(al_escribir):
            al_escribir()
        self.ruta.write_bytes(datos)

    def cerrar(self) -> None:
        self._abierta = False


@pytest.fixture
def exclusion_de_test(monkeypatch: pytest.MonkeyPatch) -> str:
    if os.name == "nt":
        return "real"
    monkeypatch.setattr(
        binder_module,
        "adquirir_exclusion_ini",
        lambda ruta, **_kwargs: _ExclusionPosix(pathlib.Path(ruta)),
    )
    return "doble_posix"


def _objetivo_desde_rig(rig: RigStockManual) -> ObjetivoTransicionGoldenMaster:
    return ObjetivoTransicionGoldenMaster(
        storage_root=rig.storage,
        mo2_instance_dir=rig.mo2_active_global,
        clone_id=rig.clone_id,
        transition_policy=BinderTransitionPolicy.STOCK_INDEPENDENT_TRANSITION,
        managed_source_root=rig.managed_source,
        outgoing_manual_runtime_root=rig.manual_runtime,
        stock_source_root=rig.stock_source,
        approved_stock_reference_digest_file=rig.approved_digest_file,
        config_path=rig.config_path,
        environ=rig.environ,
        probes=rig.probes_globales_activos(),
    )


def _crear_sender_simulado() -> MagicMock:
    sender = MagicMock()
    siguiente_id = {"valor": 100}
    sender._mensajes_enviados = []

    async def _send(chat_id: int, text: str, reply_markup: dict | None = None, **_kwargs: object) -> TelegramMessage:
        siguiente_id["valor"] += 1
        msg = TelegramMessage(chat_id=chat_id, message_id=siguiente_id["valor"])
        sender._mensajes_enviados.append(msg)
        return msg

    sender.send = AsyncMock(side_effect=_send)
    sender.edit_message = AsyncMock()
    sender.answer_callback_query = AsyncMock()
    return sender


def _construir_entorno(
    rig: RigStockManual,
    *,
    operador: int | None = OPERADOR,
    sender: MagicMock | None = None,
    hitl: HITLGuard | None = None,
) -> tuple[CoordinadorTelegramGoldenMaster, TelegramWebhook, TelegramPolling, MagicMock, MagicMock]:
    sender_mock = sender or _crear_sender_simulado()
    router = MagicMock()
    router.chat = AsyncMock(return_value="respuesta-llm-no-esperada")
    session = MagicMock(spec=aiohttp.ClientSession)
    coord = CoordinadorTelegramGoldenMaster(
        sender=sender_mock,
        operador_autorizado=operador,
        objetivo=_objetivo_desde_rig(rig),
    )
    webhook = TelegramWebhook(
        router=router,
        sender=sender_mock,
        session=session,
        hitl=hitl,
        authorized_user_id=operador,
        hitl_registry=TelegramHITLMessageRegistry(),
        golden_master_coordinator=coord,
    )
    polling = TelegramPolling(
        token="123:ABC",
        webhook_handler=webhook,
        gateway=MagicMock(),
        session=session,
        interval=0,
        authorized_chat_id=operador,
    )
    return coord, webhook, polling, sender_mock, router


def _update_texto(
    update_id: int,
    text: str,
    *,
    user_id: int = OPERADOR,
    chat_id: int = OPERADOR,
    chat_type: str | None = "private",
    extra_msg: dict[str, object] | None = None,
    extra_root: dict[str, object] | None = None,
) -> dict[str, object]:
    chat: dict[str, object] = {"id": chat_id}
    if chat_type is not None:
        chat["type"] = chat_type
    msg: dict[str, object] = {
        "message_id": 500 + update_id,
        "text": text,
        "chat": chat,
        "from": {"id": user_id},
    }
    if extra_msg:
        msg.update(extra_msg)
    update: dict[str, object] = {"update_id": update_id, "message": msg}
    if extra_root:
        update.update(extra_root)
    return update


def _update_callback(
    update_id: int,
    data: str,
    *,
    user_id: int = OPERADOR,
    chat_id: int = OPERADOR,
    chat_type: str | None = "private",
    message_id: int = 101,
    extra_msg: dict[str, object] | None = None,
    extra_query: dict[str, object] | None = None,
) -> dict[str, object]:
    chat: dict[str, object] = {"id": chat_id}
    if chat_type is not None:
        chat["type"] = chat_type
    msg: dict[str, object] = {"message_id": message_id, "chat": chat}
    if extra_msg:
        msg.update(extra_msg)
    query: dict[str, object] = {
        "id": f"cb-{update_id}",
        "from": {"id": user_id},
        "message": msg,
        "data": data,
    }
    if extra_query:
        query.update(extra_query)
    return {"update_id": update_id, "callback_query": query}


def _extraer_token_de_ultimo_envio(sender: MagicMock, accion: str = "approve") -> tuple[str, int, str]:
    """Extrae (callback_data, message_id, solicitud_id) del mensaje de presentación enviado."""
    import re

    assert sender.send.await_count >= 1
    ultimo_call = sender.send.await_args_list[-1]
    texto = ultimo_call.args[1]
    markup = ultimo_call.kwargs["reply_markup"]
    fila = markup["inline_keyboard"][0]
    prefijo = f"gm:{accion}:"
    callback_data = next(btn["callback_data"] for btn in fila if btn["callback_data"].startswith(prefijo))
    enviados = getattr(sender, "_mensajes_enviados", None)
    msg_id = enviados[-1].message_id if isinstance(enviados, list) and enviados else 100 + sender.send.await_count
    match = re.search(r"<code>([^<]+)</code>", texto)
    assert match is not None, texto
    solicitud_id = match.group(1)
    return callback_data, msg_id, solicitud_id


def _huellas(rig: RigStockManual) -> dict[str, str]:
    base = rig.storage.parent
    return {
        ruta: digest
        for ruta, digest in snapshot_sha256_recursivo([base]).items()
        if pathlib.Path(ruta).name != "frozen-runtime.lock"
    }


# ---------------------------------------------------------------------------
# 1. Contrato de callback data y aislamiento de espacios de nombres
# ---------------------------------------------------------------------------


class TestContratoCallbacksYNamespaces:
    def test_callback_gm_respeta_limite_64_bytes_y_parsea_acciones(self) -> None:
        for accion in ("approve", "deny", "cancel"):
            cb = build_gm_callback_data(accion, "tok-abc_123")
            assert cb.startswith(f"gm:{accion}:")
            assert len(cb.encode("utf-8")) <= 64
            assert parse_gm_callback_data(cb) == (accion, "tok-abc_123")

        assert parse_gm_callback_data("hitl:approve:tok-abc_123") is None
        assert parse_gm_callback_data("gm:escalate:tok-abc_123") is None
        with pytest.raises(ValueError):
            build_gm_callback_data("approve", "x" * 60)

    @pytest.mark.asyncio
    async def test_gm_callback_y_comandos_nunca_tocan_hitl_guard_ni_llm(self, tmp_path: pathlib.Path) -> None:
        rig = RigStockManual(tmp_path, steam_activo=True)
        hitl = HITLGuard()
        hitl.respond = AsyncMock()
        coord, _webhook, polling, sender, router = _construir_entorno(rig, hitl=hitl)
        try:
            await polling._process_raw_update(_update_callback(1, "gm:approve:token-inexistente"))
            await polling._process_raw_update(_update_texto(2, "/gm_desconocido"))

            hitl.respond.assert_not_awaited()
            router.chat.assert_not_awaited()
            sender.answer_callback_query.assert_awaited()
        finally:
            await coord.cerrar()


# ---------------------------------------------------------------------------
# 2. Compuerta productiva cerrada por defecto y flujo E2E autorizado
# ---------------------------------------------------------------------------


class TestEmisionCerradaYFlujoAutorizado:
    @pytest.mark.asyncio
    async def test_flujo_telegram_con_bandera_cerrada_rechaza_emision_sin_mutar(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: con el kill-switch EMISION_PRODUCTIVA_HABILITADA=False, el botón Aprobar no emite nada."""
        # Arrange
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", False)
        rig = RigStockManual(tmp_path, steam_activo=True)
        antes = _huellas(rig)
        coord, _webhook, polling, sender, router = _construir_entorno(rig)
        try:
            # Act
            await polling._process_raw_update(_update_texto(10, "/gm_preparar"))
            await coord.esperar_idle()
            cb_data, msg_id, _ = _extraer_token_de_ultimo_envio(sender, "approve")
            await polling._process_raw_update(_update_callback(11, cb_data, message_id=msg_id))
            await coord.esperar_idle()

            # Assert
            router.chat.assert_not_awaited()
            assert not list(issuances_state_dir(rig.storage).iterdir())
            assert not transition_journal_path(rig.storage).exists()
            assert _huellas(rig) == antes
            ultimo_msg = sender.send.await_args_list[-1].args[1]
            assert "EMISION_PRODUCTIVA_HABILITADA" in ultimo_msg or "cerrada" in ultimo_msg.casefold()
            # El prompt se cerró limpiamente: se puede volver a preparar después.
            await polling._process_raw_update(_update_texto(12, "/gm_preparar"))
            await coord.esperar_idle()
            assert sender.send.await_count >= 3
        finally:
            await coord.cerrar()

    @SOLO_WINDOWS
    @pytest.mark.asyncio
    async def test_e2e_autorizado_boton_inline_ejecuta_transicion_completa(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, exclusion_de_test: str
    ) -> None:
        """AAA: /gm_estado → /gm_preparar → clic botón Aprobar → witness CONSUMED e INI apuntando al Clone."""
        # Arrange
        rig = RigStockManual(tmp_path, steam_activo=True)
        antes = _huellas(rig)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        coord, _webhook, polling, sender, router = _construir_entorno(rig)
        try:
            # Act 1: diagnóstico inicial
            await polling._process_raw_update(_update_texto(20, "/gm_estado"))
            await coord.esperar_idle()
            assert "limpio" in sender.send.await_args_list[-1].args[1].casefold()

            # Act 2: preparar presentación en Telegram
            await polling._process_raw_update(_update_texto(21, "/gm_preparar"))
            await coord.esperar_idle()
            cb_data, msg_id, _ = _extraer_token_de_ultimo_envio(sender, "approve")

            # Act 3: clic del operador autorizado en botón inline
            await polling._process_raw_update(_update_callback(22, cb_data, message_id=msg_id))
            await coord.esperar_idle()

            # Assert: superficies y autoridad durable
            router.chat.assert_not_awaited()
            evidencia_ini = leer_game_path_de_mo2(rig.mo2_active_global / "modorganizer.ini")
            assert evidencia_ini.state is ObservationState.OBSERVED
            assert pathlib.Path(evidencia_ini.path or "").resolve() == rig.clone_root.resolve()
            cfg = tomllib.loads(rig.config_path.read_text(encoding="utf-8"))
            assert os.path.normcase(cfg["skyrim_path"]) == os.path.normcase(str(rig.clone_root))

            autoridad = derivar_autoridad_aprobacion(rig.storage)
            assert len(autoridad.witnesses) == 1
            assert len(autoridad.tombstones) == 1
            assert cargar_ledger_aprobacion(rig.storage).ledger.state is ApprovalLifecycle.CONSUMED
            assert (
                journal_module.cargar_journal_transicion(rig.storage).disposition
                is journal_module.JournalDisposition.NONE
            )

            despues = _huellas(rig)
            for prohibida in (rig.managed_source, rig.stock_source, rig.manual_runtime, rig.storage / "versions"):
                prefijo = str(prohibida)
                for clave, valor in antes.items():
                    if clave.startswith(prefijo):
                        assert despues[clave] == valor
            assert exclusion_de_test in {"real", "doble_posix"}
        finally:
            await coord.cerrar()

    @SOLO_WINDOWS
    @pytest.mark.asyncio
    async def test_e2e_comando_texto_gm_aprobar_con_solicitud_id(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, exclusion_de_test: str
    ) -> None:
        """AAA: /gm_aprobar <solicitud_id> exacto también ejecuta la transición verificada."""
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        coord, _webhook, polling, sender, _router = _construir_entorno(rig)
        try:
            await polling._process_raw_update(_update_texto(30, "/gm_preparar"))
            await coord.esperar_idle()
            _cb, _msg_id, solicitud_id = _extraer_token_de_ultimo_envio(sender, "approve")

            await polling._process_raw_update(_update_texto(31, f"/gm_aprobar {solicitud_id}"))
            await coord.esperar_idle()

            evidencia_ini = leer_game_path_de_mo2(rig.mo2_active_global / "modorganizer.ini")
            assert pathlib.Path(evidencia_ini.path or "").resolve() == rig.clone_root.resolve()
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("accion", ["deny", "cancel"])
    async def test_rechazo_y_cancelacion_no_emiten_y_permiten_nueva_preparacion(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, accion: str
    ) -> None:
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        coord, _webhook, polling, sender, _router = _construir_entorno(rig)
        try:
            await polling._process_raw_update(_update_texto(40, "/gm_preparar"))
            await coord.esperar_idle()
            cb_data, msg_id, _ = _extraer_token_de_ultimo_envio(sender, accion)

            await polling._process_raw_update(_update_callback(41, cb_data, message_id=msg_id))
            await coord.esperar_idle()

            assert not list(issuances_state_dir(rig.storage).iterdir())
            sender.edit_message.assert_awaited()
            # Reintento limpio permitido
            await polling._process_raw_update(_update_texto(42, "/gm_preparar"))
            await coord.esperar_idle()
            assert sender.send.await_count >= 2
        finally:
            await coord.cerrar()


# ---------------------------------------------------------------------------
# 3. Pruebas negativas de autenticación, identidad, replay y sesión
# ---------------------------------------------------------------------------


class TestSeguridadIdentidadReplayYSesion:
    @pytest.mark.asyncio
    async def test_rechaza_tercero_grupo_faltante_tipo_y_reenvios(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        coord, webhook, polling, sender, _router = _construir_entorno(rig)
        try:
            await polling._process_raw_update(_update_texto(100, "/gm_preparar"))
            await coord.esperar_idle()
            cb_approve, msg_id, solicitud_id = _extraer_token_de_ultimo_envio(sender, "approve")

            updates_maliciosos = [
                # Tercero en texto y en callback
                _update_texto(101, f"/gm_aprobar {solicitud_id}", user_id=OTRO_USUARIO, chat_id=OTRO_USUARIO),
                _update_callback(102, cb_approve, user_id=OTRO_USUARIO, chat_id=OTRO_USUARIO, message_id=msg_id),
                # Grupo / chat != from / sin chat.type=private
                _update_texto(103, f"/gm_aprobar {solicitud_id}", user_id=OPERADOR, chat_id=-100123, chat_type="group"),
                _update_callback(
                    104, cb_approve, user_id=OPERADOR, chat_id=OPERADOR, chat_type="group", message_id=msg_id
                ),
                _update_callback(
                    105, cb_approve, user_id=OPERADOR, chat_id=OPERADOR, chat_type=None, message_id=msg_id
                ),
                # Reenvíos clásicos y modernos Bot API 7+ / respuesta a reenviado / canal
                _update_texto(106, f"/gm_aprobar {solicitud_id}", extra_msg={"forward_date": 1700000000}),
                _update_texto(107, f"/gm_aprobar {solicitud_id}", extra_msg={"forward_origin": {"type": "user"}}),
                _update_callback(
                    108,
                    cb_approve,
                    message_id=msg_id,
                    extra_msg={"forward_origin": {"type": "user"}},
                ),
                _update_callback(
                    109,
                    cb_approve,
                    message_id=msg_id,
                    extra_msg={"reply_to_message": {"forward_from": {"id": OTRO_USUARIO}}},
                ),
                _update_texto(110, f"/gm_aprobar {solicitud_id}", extra_msg={"sender_chat": {"id": -1009}}),
                # Bool spoofing como entero
                _update_texto(111, "/gm_preparar", user_id=True, chat_id=True),  # type: ignore[arg-type]
                # Llamada directa saltando polling
                _update_callback(112, cb_approve, user_id=OTRO_USUARIO, chat_id=OPERADOR, message_id=msg_id),
            ]
            for upd in updates_maliciosos:
                await webhook.process_update(upd)
                await coord.esperar_idle()

            assert not list(issuances_state_dir(rig.storage).iterdir())
            # La sesión legítima sigue abierta tras los rechazos (ningún tercero la rompió)
            # Rechaza además argumentos inyectados en /gm_preparar o ID incorrecto en /gm_aprobar
            await polling._process_raw_update(_update_texto(113, "/gm_preparar C:\\ruta\\inyectada"))
            await polling._process_raw_update(_update_texto(114, "/gm_aprobar solicitud-falsa"))
            await polling._process_raw_update(_update_texto(115, "/gm_aprobar"))
            await coord.esperar_idle()
            assert not list(issuances_state_dir(rig.storage).iterdir())
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_rechaza_doble_clic_y_replay_con_worker_bloqueado(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        barrera_entrada = threading.Event()
        liberar_worker = threading.Event()
        invocaciones = {"conteo": 0}
        original = SesionTransicionGoldenMaster.decidir_y_emitir

        def _decidir_lento(self, *, solicitud, decision, identidad):
            invocaciones["conteo"] += 1
            barrera_entrada.set()
            assert liberar_worker.wait(timeout=15.0)
            return original(self, solicitud=solicitud, decision=decision, identidad=identidad)

        monkeypatch.setattr(SesionTransicionGoldenMaster, "decidir_y_emitir", _decidir_lento)

        coord, _webhook, polling, sender, _router = _construir_entorno(rig)
        try:
            await polling._process_raw_update(_update_texto(200, "/gm_preparar"))
            await coord.esperar_idle()
            cb_approve, msg_id, _ = _extraer_token_de_ultimo_envio(sender, "approve")

            # Primer clic entra al worker y queda bloqueado antes de terminar
            await polling._process_raw_update(_update_callback(201, cb_approve, message_id=msg_id))
            assert await asyncio.to_thread(barrera_entrada.wait, 15.0)

            # Segundo clic (doble clic con update_id nuevo) + /gm_preparar concurrente deben rechazarse al instante
            await polling._process_raw_update(_update_callback(202, cb_approve, message_id=msg_id))
            await polling._process_raw_update(_update_texto(203, "/gm_preparar"))

            liberar_worker.set()
            await coord.esperar_idle()

            assert invocaciones["conteo"] == 1
            # Replay posterior de un token ya resuelto/consumido
            await polling._process_raw_update(_update_callback(204, cb_approve, message_id=msg_id))
            await coord.esperar_idle()
            assert invocaciones["conteo"] == 1
        finally:
            liberar_worker.set()
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_sesion_expirada_tras_reinicio_y_token_de_sesion_anterior_no_afectan_la_nueva(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)

        coord_viejo, _w1, polling_viejo, sender_viejo, _ = _construir_entorno(rig)
        await polling_viejo._process_raw_update(_update_texto(300, "/gm_preparar"))
        await coord_viejo.esperar_idle()
        cb_viejo, msg_viejo, id_viejo = _extraer_token_de_ultimo_envio(sender_viejo, "approve")
        await coord_viejo.cerrar()

        # Nuevo proceso / instancia limpia: el botón del proceso muerto NO puede aprobar ni mutar
        coord_nuevo, _w2, polling_nuevo, sender_nuevo, _ = _construir_entorno(rig)
        try:
            await polling_nuevo._process_raw_update(_update_callback(301, cb_viejo, message_id=msg_viejo))
            await polling_nuevo._process_raw_update(_update_texto(302, f"/gm_aprobar {id_viejo}"))
            await coord_nuevo.esperar_idle()
            assert not list(issuances_state_dir(rig.storage).iterdir())

            # Ahora preparamos una sesión nueva B; reenviar el token de A NO rompe ni aprueba B
            await polling_nuevo._process_raw_update(_update_texto(303, "/gm_preparar"))
            await coord_nuevo.esperar_idle()
            await polling_nuevo._process_raw_update(_update_callback(304, cb_viejo, message_id=msg_viejo))
            await polling_nuevo._process_raw_update(_update_texto(305, f"/gm_aprobar {id_viejo}"))
            await coord_nuevo.esperar_idle()
            assert not list(issuances_state_dir(rig.storage).iterdir())
            assert coord_nuevo.tiene_solicitud_abierta is True
        finally:
            await coord_nuevo.cerrar()

    @pytest.mark.asyncio
    async def test_fail_closed_con_operador_none(self, tmp_path: pathlib.Path) -> None:
        rig = RigStockManual(tmp_path, steam_activo=True)
        coord, webhook, _polling, sender, _router = _construir_entorno(rig, operador=None)
        try:
            await webhook.process_update(_update_texto(350, "/gm_estado"))
            await coord.esperar_idle()
            sender.send.assert_not_awaited()
        finally:
            await coord.cerrar()


# ---------------------------------------------------------------------------
# 4. Event loop libre, cancelación con worker vivo, desconexión y shutdown
# ---------------------------------------------------------------------------


class TestConcurrenciaCancelacionYDesconexion:
    @pytest.mark.asyncio
    async def test_no_bloquea_el_event_loop_durante_worker_y_resiste_cancelacion_repetida(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: aunque preparar tarde bloqueado en un hilo, el event loop late y cancel espera terminalidad."""
        rig = RigStockManual(tmp_path, steam_activo=True)
        adentro = threading.Event()
        soltar = threading.Event()
        salio = threading.Event()
        original_preparar = SesionTransicionGoldenMaster.preparar

        def _preparar_lento(self, *, identidad, entregar, transition_id=None):
            adentro.set()
            try:
                assert soltar.wait(timeout=15.0)
                return original_preparar(self, identidad=identidad, entregar=entregar, transition_id=transition_id)
            finally:
                salio.set()

        monkeypatch.setattr(SesionTransicionGoldenMaster, "preparar", _preparar_lento)
        coord, _webhook, _polling, _sender, _router = _construir_entorno(rig)
        try:
            tarea = asyncio.create_task(coord.procesar_actualizacion(_update_texto(400, "/gm_preparar")))
            assert await asyncio.to_thread(adentro.wait, 15.0)

            # Verificar que el event loop NO está bloqueado mientras el worker corre
            latidos = 0
            for _ in range(5):
                await asyncio.sleep(0.01)
                latidos += 1
            assert latidos == 5

            # Cancelación repetida mientras el worker sigue vivo
            tarea.cancel()
            await asyncio.sleep(0.02)
            assert not tarea.done(), "la coroutine no debe declararse terminada con el worker aún vivo"
            assert not salio.is_set()
            tarea.cancel()
            await asyncio.sleep(0.02)
            assert not tarea.done()

            soltar.set()
            with pytest.raises(asyncio.CancelledError):
                await tarea

            assert salio.is_set()
            assert coord.tiene_solicitud_abierta is False
        finally:
            soltar.set()
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_desconexion_durante_entrega_de_presentacion_cancela_sin_dejar_huerfanos(
        self, tmp_path: pathlib.Path
    ) -> None:
        rig = RigStockManual(tmp_path, steam_activo=True)
        sender = _crear_sender_simulado()
        fallos = {"primero": True}

        async def _send_con_corte(chat_id: int, text: str, reply_markup: dict | None = None, **_kw: object):
            if fallos["primero"] and reply_markup is not None:
                fallos["primero"] = False
                raise TelegramSendError("network drop 502")
            return TelegramMessage(chat_id=chat_id, message_id=701)

        sender.send = AsyncMock(side_effect=_send_con_corte)
        coord, _webhook, polling, _sender, _router = _construir_entorno(rig, sender=sender)
        try:
            await polling._process_raw_update(_update_texto(420, "/gm_preparar"))
            await coord.esperar_idle()
            assert coord.tiene_solicitud_abierta is False

            # Tras reconexión, otro /gm_preparar debe funcionar sin estado pegado
            await polling._process_raw_update(_update_texto(421, "/gm_preparar"))
            await coord.esperar_idle()
            assert coord.tiene_solicitud_abierta is True
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_cierre_desbloquea_entrega_colgada_sin_deadlock(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rig = RigStockManual(tmp_path, steam_activo=True)
        sender = _crear_sender_simulado()
        envio_iniciado = asyncio.Event()

        async def _send_eterno(chat_id: int, text: str, reply_markup: dict | None = None, **_kw: object):
            assert reply_markup is not None, f"se esperaba entrega de presentación interactiva, no {text!r}"
            envio_iniciado.set()
            await asyncio.Future()

        sender.send = AsyncMock(side_effect=_send_eterno)
        coord, _webhook, polling, _sender, _router = _construir_entorno(rig, sender=sender)
        try:
            await polling._process_raw_update(_update_texto(440, "/gm_preparar"))
            # RigStockManual + hashing + preflight pueden exceder 3s bajo carga Windows/CI antes de enviar
            await asyncio.wait_for(envio_iniciado.wait(), timeout=15.0)

            # cerrar() cancela la entrega en vuelo y termina rápido sin deadlock ni esperar delivery_timeout (20s)
            await asyncio.wait_for(coord.cerrar(), timeout=3.0)
            assert coord.tiene_solicitud_abierta is False
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_desconexion_post_decision_en_envio_final_libera_single_flight(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: si Telegram cae al reportar o editar tras decidir, el coordinador libera el estado single-flight."""
        rig = RigStockManual(tmp_path, steam_activo=True)
        sender = _crear_sender_simulado()
        coord, _webhook, polling, _sender, _router = _construir_entorno(rig, sender=sender)
        try:
            await polling._process_raw_update(_update_texto(450, "/gm_preparar"))
            await coord.esperar_idle()
            cb_deny, msg_id, _ = _extraer_token_de_ultimo_envio(sender, "deny")

            sender.edit_message = AsyncMock(side_effect=TelegramSendError("edit drop"))
            sender.send = AsyncMock(side_effect=TelegramSendError("send drop"))
            await polling._process_raw_update(_update_callback(451, cb_deny, message_id=msg_id))
            await coord.esperar_idle()

            assert coord.tiene_solicitud_abierta is False
            sender.send = AsyncMock(return_value=TelegramMessage(chat_id=OPERADOR, message_id=777))
            await polling._process_raw_update(_update_texto(452, "/gm_preparar"))
            await coord.esperar_idle()
            assert coord.tiene_solicitud_abierta is True
        finally:
            await coord.cerrar()


# ---------------------------------------------------------------------------
# 5. Config fail-closed, hot-reload, crash, reanudación y abandono autorizado
# ---------------------------------------------------------------------------


def _simular_crash_pre_pending(rig: RigStockManual, monkeypatch: pytest.MonkeyPatch) -> str:
    """Emite, quema aprobación e inyecta fallo antes de publicar PENDING; devuelve transition_id reanudable."""
    monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
    sesion_prev = SesionTransicionGoldenMaster(**_objetivo_desde_rig(rig).to_sesion_kwargs())
    identidad = verificar_identidad_telegram(
        {"from": {"id": OPERADOR}, "chat": {"id": OPERADOR, "type": "private"}},
        operador_configurado=OPERADOR,
    )
    solicitud = sesion_prev.preparar(identidad=identidad, entregar=lambda _p: None)
    consentimiento = sesion_prev.decidir_y_emitir(
        solicitud=solicitud, decision=DecisionConsentimiento.APROBAR, identidad=identidad
    )
    assert consentimiento is not None
    original = recovery_module.capturar_registro

    def _fallar_antes_de_pending(*_args: object, **_kwargs: object) -> object:
        raise recovery_module.RecuperacionError("crash simulado entre CONSUME y PENDING")

    monkeypatch.setattr(recovery_module, "capturar_registro", _fallar_antes_de_pending)
    try:
        with pytest.raises(Exception):  # noqa: B017 — el tipo de fallo pre-PENDING lo envuelve el binder
            sesion_prev.ejecutar(solicitud=solicitud, consentimiento=consentimiento)
    finally:
        monkeypatch.setattr(recovery_module, "capturar_registro", original)

    diag = diagnosticar_estado_durable(rig.storage)
    assert diag.estado is EstadoDurable.REANUDABLE
    assert diag.transicion_reanudable is not None
    return diag.transicion_reanudable


class TestReanudacionCrashYAbandono:
    @SOLO_WINDOWS
    @pytest.mark.asyncio
    async def test_crash_pre_pending_diagnostico_y_reanudacion_por_telegram(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, exclusion_de_test: str
    ) -> None:
        """AAA: tras emitir y consumir sin publicar PENDING, un coordinador nuevo diagnostica REANUDABLE y reanuda."""
        # Arrange: simular aprobación emitida y consumida sin PENDING publicado
        rig = RigStockManual(tmp_path, steam_activo=True)
        tx_id = _simular_crash_pre_pending(rig, monkeypatch)

        # Act: nuevo proceso Telegram consulta /gm_estado y luego ejecuta /gm_reanudar
        coord, _webhook, polling, sender, _router = _construir_entorno(rig)
        try:
            await polling._process_raw_update(_update_texto(500, "/gm_estado"))
            await coord.esperar_idle()
            texto_diag = sender.send.await_args_list[-1].args[1]
            assert "reanudable" in texto_diag.casefold()
            assert tx_id in texto_diag

            # Un tercero NO puede reanudar
            await polling._process_raw_update(
                _update_texto(501, f"/gm_reanudar {tx_id}", user_id=OTRO_USUARIO, chat_id=OTRO_USUARIO)
            )
            await coord.esperar_idle()
            assert diagnosticar_estado_durable(rig.storage).estado is EstadoDurable.REANUDABLE

            # Operador autorizado sí reanuda
            await polling._process_raw_update(_update_texto(502, f"/gm_reanudar {tx_id}"))
            await coord.esperar_idle()

            evidencia_ini = leer_game_path_de_mo2(rig.mo2_active_global / "modorganizer.ini")
            assert pathlib.Path(evidencia_ini.path or "").resolve() == rig.clone_root.resolve()
            assert diagnosticar_estado_durable(rig.storage).estado is EstadoDurable.LIMPIO
            assert exclusion_de_test in {"real", "doble_posix"}
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_abandono_autorizado_deja_estado_limpio_y_conserva_invariantes(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Abandono autorizado cierra la transición pre-PENDING sin emitir ni mutar superficies."""
        rig = RigStockManual(tmp_path, steam_activo=True)
        antes = _huellas(rig)
        ini_inicial = leer_game_path_de_mo2(rig.mo2_active_global / "modorganizer.ini")
        tx_id = _simular_crash_pre_pending(rig, monkeypatch)

        coord, _webhook, polling, sender, router = _construir_entorno(rig)
        try:
            # Exige motivo explícito
            await polling._process_raw_update(_update_texto(600, f"/gm_abandonar {tx_id}"))
            await coord.esperar_idle()
            assert diagnosticar_estado_durable(rig.storage).estado is EstadoDurable.REANUDABLE

            # Abandona con motivo y autoría verificada
            await polling._process_raw_update(_update_texto(601, f"/gm_abandonar {tx_id} cancelar ventana previa"))
            await coord.esperar_idle()
            diag = diagnosticar_estado_durable(rig.storage)
            assert diag.estado is EstadoDurable.LIMPIO
            assert diag.transicion_en_curso is None
            assert diag.transicion_reanudable is None
            assert (
                journal_module.cargar_journal_transicion(rig.storage).disposition
                is journal_module.JournalDisposition.ABSENT
            )

            autoridad = derivar_autoridad_aprobacion(rig.storage)
            assert len(autoridad.witnesses) == 1
            assert len(autoridad.tombstones) == 1
            assert cargar_ledger_aprobacion(rig.storage).ledger.state is ApprovalLifecycle.CONSUMED

            # Tras el abandono no puede reanudarse la transición cerrada
            await polling._process_raw_update(_update_texto(602, f"/gm_reanudar {tx_id}"))
            await coord.esperar_idle()
            texto_tras_abandono = sender.send.await_args_list[-1].args[1].casefold()
            assert "no se pudo reanudar" in texto_tras_abandono
            assert "no hay ninguna aprobación consumida" in texto_tras_abandono
            assert "estado=limpio" in texto_tras_abandono
            router.chat.assert_not_awaited()

            ini_despues = leer_game_path_de_mo2(rig.mo2_active_global / "modorganizer.ini")
            assert ini_despues.state is ini_inicial.state
            assert pathlib.Path(ini_despues.path or "").resolve() == pathlib.Path(ini_inicial.path or "").resolve()
            despues = _huellas(rig)
            for prohibida in (rig.managed_source, rig.stock_source, rig.manual_runtime, rig.storage / "versions"):
                prefijo = str(prohibida)
                for clave, valor in antes.items():
                    if clave.startswith(prefijo):
                        assert despues[clave] == valor
        finally:
            await coord.cerrar()

    @SOLO_WINDOWS
    @pytest.mark.asyncio
    async def test_rechazo_reanudar_post_pending_tras_fallo_real_inyectado(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, exclusion_de_test: str
    ) -> None:
        """Una transición válida que falla tras publicar PENDING real exige recuperación manual del dueño."""
        rig = RigStockManual(tmp_path, steam_activo=True)
        antes = _huellas(rig)
        ini_inicial = leer_game_path_de_mo2(rig.mo2_active_global / "modorganizer.ini")
        assert ini_inicial.state is ObservationState.OBSERVED
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)

        inyectado: list[journal_module.JournalDisposition] = []

        def _fallar_post_pending(
            _exclusion: object,
            _target_clone_root: object,
            *,
            plan_ejecutables: object = None,
            al_escribir: object = None,
        ) -> None:
            inyectado.append(journal_module.cargar_journal_transicion(rig.storage).disposition)
            raise mo2_ini_escritura.Mo2IniEscrituraError("fallo real inyectado tras publicar PENDING")

        monkeypatch.setattr(binder_module, "actualizar_game_path_por_handle", _fallar_post_pending)

        coord, _webhook, polling, sender, router = _construir_entorno(rig)
        try:
            # 1. Preparación y aprobación real que publica PENDING antes del fallo inyectado
            await polling._process_raw_update(_update_texto(610, "/gm_preparar"))
            await coord.esperar_idle()
            cb_data, msg_id, _ = _extraer_token_de_ultimo_envio(sender, "approve")

            await polling._process_raw_update(_update_callback(611, cb_data, message_id=msg_id))
            await coord.esperar_idle()

            assert inyectado == [journal_module.JournalDisposition.PENDING_PROMOTION]
            diag = diagnosticar_estado_durable(rig.storage)
            assert diag.estado is EstadoDurable.PENDIENTE_RECUPERABLE
            assert diag.journal_disposition is journal_module.JournalDisposition.PENDING_PROMOTION
            assert diag.transicion_en_curso is not None
            assert diag.transicion_reanudable is None
            tx_id = diag.transicion_en_curso

            autoridad_tras_fallo = derivar_autoridad_aprobacion(rig.storage)
            assert len(autoridad_tras_fallo.witnesses) == 1
            assert len(autoridad_tras_fallo.tombstones) == 1
            assert cargar_ledger_aprobacion(rig.storage).ledger.state is ApprovalLifecycle.CONSUMED

            # 2. /gm_estado y /gm_reanudar recorren el control real post-PENDING y exigen recuperación del dueño
            await polling._process_raw_update(_update_texto(612, "/gm_estado"))
            await coord.esperar_idle()
            texto_estado = sender.send.await_args_list[-1].args[1].casefold()
            assert "pendiente_recuperable" in texto_estado
            assert tx_id.casefold() in texto_estado

            await polling._process_raw_update(_update_texto(613, f"/gm_reanudar {tx_id}"))
            await coord.esperar_idle()
            texto_reanudar = sender.send.await_args_list[-1].args[1]
            assert (
                "La transición ya publicó <code>PENDING</code> y requiere recuperación manual del dueño"
                in texto_reanudar
            )
            assert "<code>recuperar_transicion_interrumpida</code>" in texto_reanudar
            assert "<code>reconciliar_journal</code>" in texto_reanudar
            assert "dejó un PENDING publicado: el burn-first gastó la aprobación" in texto_reanudar

            # 3. No aparecen nuevas emisiones ni consumos, ni muta el INI ni las rutas reales
            envios_antes_reintento = sender.send.await_count
            await polling._process_raw_update(_update_texto(614, "/gm_preparar"))
            await coord.esperar_idle()
            assert sender.send.await_count == envios_antes_reintento + 1
            ultimo_envio = sender.send.await_args_list[-1]
            assert ultimo_envio.kwargs.get("reply_markup") is None
            assert "hay un pending (pending_promotion)" in ultimo_envio.args[1].casefold()

            router.chat.assert_not_awaited()
            autoridad_final = derivar_autoridad_aprobacion(rig.storage)
            assert len(autoridad_final.witnesses) == 1
            assert len(autoridad_final.tombstones) == 1
            assert cargar_ledger_aprobacion(rig.storage).ledger.state is ApprovalLifecycle.CONSUMED

            diag_final = diagnosticar_estado_durable(rig.storage)
            assert diag_final.estado is EstadoDurable.PENDIENTE_RECUPERABLE
            assert diag_final.journal_disposition is journal_module.JournalDisposition.PENDING_PROMOTION
            assert diag_final.transicion_en_curso == tx_id

            ini_despues = leer_game_path_de_mo2(rig.mo2_active_global / "modorganizer.ini")
            assert ini_despues.state is ObservationState.OBSERVED
            assert pathlib.Path(ini_despues.path or "").resolve() == pathlib.Path(ini_inicial.path or "").resolve()

            despues = _huellas(rig)
            for prohibida in (rig.managed_source, rig.stock_source, rig.manual_runtime, rig.storage / "versions"):
                prefijo = str(prohibida)
                for clave, valor in antes.items():
                    if clave.startswith(prefijo):
                        assert despues[clave] == valor
            assert exclusion_de_test in {"real", "doble_posix"}
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_resolver_objetivo_desde_config_y_rechazo_sin_configurar(self, tmp_path: pathlib.Path) -> None:
        """AAA: TOML incompleto o policy inválida devuelven None (fail-closed) y /gm_preparar no muta nada."""
        incompleto = tmp_path / "incompleto.toml"
        incompleto.write_text('[golden_master]\nstorage_root = "X:\\\\FR"\n', encoding="utf-8")
        assert resolver_objetivo_golden_master_desde_config(Config(incompleto), config_path=incompleto) is None

        politica_invalida = tmp_path / "politica_mala.toml"
        politica_invalida.write_text(
            '[golden_master]\nstorage_root = "X:\\\\FR"\nmo2_instance_dir = "X:\\\\MO2"\nclone_id = "c1"\ntransition_policy = "INVENTADA"\n',
            encoding="utf-8",
        )
        assert (
            resolver_objetivo_golden_master_desde_config(Config(politica_invalida), config_path=politica_invalida)
            is None
        )

        sender = _crear_sender_simulado()
        coord = CoordinadorTelegramGoldenMaster(sender=sender, operador_autorizado=OPERADOR, objetivo=None)
        webhook = TelegramWebhook(
            router=MagicMock(),
            sender=sender,
            session=MagicMock(spec=aiohttp.ClientSession),
            hitl=HITLGuard(),
            authorized_user_id=OPERADOR,
            hitl_registry=TelegramHITLMessageRegistry(),
            golden_master_coordinator=coord,
        )
        try:
            await webhook.process_update(_update_texto(610, "/gm_preparar"))
            await webhook.process_update(_update_callback(611, "gm:approve:token-x"))
            await coord.esperar_idle()
            assert coord.tiene_solicitud_abierta is False
            assert "no configurado" in sender.send.await_args_list[-1].args[1].casefold()
            sender.answer_callback_query.assert_awaited()
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_hot_reload_invalida_solicitud_abierta_y_limpia_operador_y_objetivo(
        self, tmp_path: pathlib.Path
    ) -> None:
        """AAA: asegurar_coordinador_golden_master ante hot-reload descarta prompts y aplica eliminación de operador/config."""
        rig = RigStockManual(tmp_path, steam_activo=True)
        cfg_file = rig.config_path

        def _esc(p: pathlib.Path) -> str:
            return str(p).replace("\\", "\\\\")

        base_toml = cfg_file.read_text(encoding="utf-8")
        cfg_file.write_text(
            base_toml
            + "\n[golden_master]\n"
            + f'storage_root = "{_esc(rig.storage)}"\n'
            + f'mo2_instance_dir = "{_esc(rig.mo2_active_global)}"\n'
            + f'clone_id = "{rig.clone_id}"\n'
            + 'transition_policy = "stock_independent_transition"\n'
            + f'managed_source_root = "{_esc(rig.managed_source)}"\n'
            + f'outgoing_manual_runtime_root = "{_esc(rig.manual_runtime)}"\n'
            + f'stock_source_root = "{_esc(rig.stock_source)}"\n'
            + f'approved_stock_reference_digest_file = "{_esc(rig.approved_digest_file)}"\n',
            encoding="utf-8",
        )
        ctx = SimpleNamespace(config_path=cfg_file, golden_master_coordinator=None, _golden_master_objetivo=None)
        sender_a = _crear_sender_simulado()
        coord = await asegurar_coordinador_golden_master(
            ctx,
            sender=sender_a,
            authorized_user_id=OPERADOR,
            local_cfg=Config(cfg_file),
        )
        assert ctx._golden_master_objetivo is not None
        assert ctx._golden_master_objetivo.storage_root == rig.storage
        assert ctx._golden_master_objetivo.clone_id == rig.clone_id
        # Inyectar entorno y probes sintéticos del rig aislado sobre el objetivo ya parseado desde Config
        coord._objetivo = dataclasses.replace(
            ctx._golden_master_objetivo,
            environ=rig.environ,
            probes=rig.probes_globales_activos(),
        )
        try:
            # Simular solicitud abierta previa en sesión (el reload debe invalidarla)
            webhook = TelegramWebhook(
                router=MagicMock(),
                sender=sender_a,
                session=MagicMock(spec=aiohttp.ClientSession),
                hitl=HITLGuard(),
                authorized_user_id=OPERADOR,
                hitl_registry=TelegramHITLMessageRegistry(),
                golden_master_coordinator=coord,
            )
            await webhook.process_update(_update_texto(620, "/gm_preparar"))
            await coord.esperar_idle()
            assert coord.tiene_solicitud_abierta is True
            cb_viejo, msg_viejo, _ = _extraer_token_de_ultimo_envio(sender_a, "approve")

            # Hot-reload con operador revocado y sección [golden_master] eliminada
            cfg_file.write_text("# sin configuracion golden master\n", encoding="utf-8")
            sender_b = _crear_sender_simulado()
            reloaded = await asegurar_coordinador_golden_master(
                ctx,
                sender=sender_b,
                authorized_user_id=None,
                local_cfg=Config(cfg_file),
            )
            assert reloaded is coord
            assert ctx._golden_master_objetivo is None
            assert coord._objetivo is None
            assert coord.tiene_solicitud_abierta is False
            sender_a.edit_message.assert_awaited()

            # Tras el reload sin operador/config, el callback viejo rechaza cerrado
            await coord.iniciar_callback(_update_callback(621, cb_viejo, message_id=msg_viejo))
            sender_b.answer_callback_query.assert_awaited()
        finally:
            await coord.cerrar()


class TestLockDeUnProcesoMuerto:
    """Si Sky-Claw murió con el lock del cofre tomado, lo que apruebe el propietario tiene que poder escribir."""

    @SOLO_WINDOWS
    async def test_aprobar_el_sellado(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, exclusion_de_test: str
    ) -> None:
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        coord, _webhook, polling, sender, _router = _construir_entorno(rig)
        try:
            await polling._process_raw_update(_update_texto(900, "/gm_preparar"))
            await coord.esperar_idle()
            aprobar, mensaje_id, _ = _extraer_token_de_ultimo_envio(sender, "approve")
            morir_con_el_lock(rig.storage)

            await polling._process_raw_update(_update_callback(901, aprobar, message_id=mensaje_id))
            await coord.esperar_idle()

            arranque = leer_game_path_de_mo2(rig.mo2_active_global / "modorganizer.ini").path
            assert pathlib.Path(arranque or "").resolve() == rig.clone_root.resolve()
        finally:
            await coord.cerrar()

    @SOLO_WINDOWS
    async def test_reanudar(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, exclusion_de_test: str
    ) -> None:
        rig = RigStockManual(tmp_path, steam_activo=True)
        transicion = _simular_crash_pre_pending(rig, monkeypatch)
        morir_con_el_lock(rig.storage)
        coord, _webhook, polling, _sender, _router = _construir_entorno(rig)
        try:
            await polling._process_raw_update(_update_texto(910, f"/gm_reanudar {transicion}"))
            await coord.esperar_idle()

            assert diagnosticar_estado_durable(rig.storage).estado is EstadoDurable.LIMPIO
            arranque = leer_game_path_de_mo2(rig.mo2_active_global / "modorganizer.ini").path
            assert pathlib.Path(arranque or "").resolve() == rig.clone_root.resolve()
        finally:
            await coord.cerrar()

    async def test_abandonar(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        rig = RigStockManual(tmp_path, steam_activo=True)
        transicion = _simular_crash_pre_pending(rig, monkeypatch)
        morir_con_el_lock(rig.storage)
        coord, _webhook, polling, _sender, _router = _construir_entorno(rig)
        try:
            await polling._process_raw_update(_update_texto(920, f"/gm_abandonar {transicion} se cortó la luz"))
            await coord.esperar_idle()

            assert diagnosticar_estado_durable(rig.storage).estado is EstadoDurable.LIMPIO
        finally:
            await coord.cerrar()

    async def test_en_otro_estado_el_lock_queda_como_estaba(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Reanudar no destraba un cofre que no espera reanudación: con un PENDING decide la recuperación."""
        rig = RigStockManual(tmp_path, steam_activo=True)
        assert diagnosticar_estado_durable(rig.storage).estado is EstadoDurable.LIMPIO
        morir_con_el_lock(rig.storage)
        coord, _webhook, polling, _sender, _router = _construir_entorno(rig)
        try:
            await polling._process_raw_update(_update_texto(930, "/gm_reanudar 7a1c0f8e-7074-4f4e-84f7-ffab9af5852f"))
            await coord.esperar_idle()

            assert inspect_frozen_runtime_root_lock(rig.storage).disposition is LockDisposition.ORPHANED
        finally:
            await coord.cerrar()

    def test_cada_trabajo_del_coordinador_declara_que_hace_con_ese_lock(self) -> None:
        """Un trabajo nuevo rompe la igualdad hasta que alguien decida si tiene que soltarlo."""
        arbol = ast.parse(inspect.getsource(CoordinadorTelegramGoldenMaster).lstrip())
        sueltan = {
            nodo.name: any(
                isinstance(llamada, ast.Call) and getattr(llamada.func, "id", "") == "_soltar_lock_huerfano"
                for llamada in ast.walk(nodo)
            )
            for nodo in ast.walk(arbol)
            if isinstance(nodo, ast.FunctionDef) and nodo.name.startswith("_trabajo_")
        }
        assert sueltan == {
            "_trabajo_diagnostico": False,  # solo lee
            "_trabajo_preparar": False,  # presenta la solicitud sin tomar el lock
            "_trabajo_consentimiento": True,
            "_trabajo_reanudar": True,
            "_trabajo_abandonar": True,
            "_trabajo_abortar_pendiente": False,  # el motor lo reclama
            "_trabajo_completar_pendiente": False,  # el motor lo reclama
        }


# ---------------------------------------------------------------------------
# 6. Fronteras AST y simetría de los tres llamadores de producción
# ---------------------------------------------------------------------------


class TestFronterasArquitectonicasYSimetria:
    def test_llm_gui_tools_y_hitl_guard_no_importan_adaptador_golden_master(self) -> None:
        prohibidos = {
            "sky_claw.app.comms.golden_master_hitl",
            "sky_claw.local.frozen_runtime.owner_consent",
            "sky_claw.local.frozen_runtime.autorizacion_hitl_transicion",
            "sky_claw.local.frozen_runtime.approval",
        }
        carpetas_aisladas = [
            RAIZ_REPO / "sky_claw" / "app" / "agent",
            RAIZ_REPO / "sky_claw" / "app" / "gui",
            RAIZ_REPO / "sky_claw" / "app" / "orchestrator",
            RAIZ_REPO / "sky_claw" / "local" / "tools",
            RAIZ_REPO / "sky_claw" / "app" / "security" / "hitl.py",
        ]
        ofensas: list[str] = []
        for destino in carpetas_aisladas:
            archivos = [destino] if destino.is_file() else list(destino.rglob("*.py"))
            for ruta in archivos:
                arbol = ast.parse(ruta.read_text(encoding="utf-8"), filename=str(ruta))
                for nodo in ast.walk(arbol):
                    if isinstance(nodo, ast.Import):
                        for alias in nodo.names:
                            if alias.name in prohibidos:
                                ofensas.append(f"{ruta}: import {alias.name}")
                    elif isinstance(nodo, ast.ImportFrom) and nodo.module:
                        for proh in prohibidos:
                            if nodo.module == proh or nodo.module.startswith(f"{proh}."):
                                ofensas.append(f"{ruta}: from {nodo.module}")
        assert ofensas == []

    def test_tres_llamadores_de_telegram_webhook_cablean_golden_master_coordinator(self) -> None:
        """Ancla enumerativa hermano contra hermano: todos los constructores productivos de TelegramWebhook."""
        sitios_esperados = {
            "sky_claw/app_context.py",
            "sky_claw/app/modes/telegram_mode.py",
            "sky_claw/app/comms/frontend_bridge.py",
        }
        encontrados: dict[str, list[bool]] = {}
        for ruta in (RAIZ_REPO / "sky_claw").rglob("*.py"):
            rel = ruta.relative_to(RAIZ_REPO).as_posix()
            arbol = ast.parse(ruta.read_text(encoding="utf-8"), filename=str(ruta))
            for nodo in ast.walk(arbol):
                if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == "TelegramWebhook":
                    tiene_kw = any(kw.arg == "golden_master_coordinator" for kw in nodo.keywords)
                    encontrados.setdefault(rel, []).append(tiene_kw)

        assert set(encontrados) == sitios_esperados
        for rel, flags in encontrados.items():
            assert all(flags), f"{rel} instancia TelegramWebhook sin golden_master_coordinator"
        assert approval_module.EMISION_PRODUCTIVA_HABILITADA is True
        assert hitl_wiring.TRANSPORT_ADAPTER == "WIRED_AND_ENABLED"

    def test_llamadores_productivos_usan_asegurar_y_cierran_coordinador(self) -> None:
        for rel in (
            "sky_claw/app_context.py",
            "sky_claw/app/modes/telegram_mode.py",
            "sky_claw/app/comms/frontend_bridge.py",
        ):
            codigo = (RAIZ_REPO / rel).read_text(encoding="utf-8")
            assert "asegurar_coordinador_golden_master" in codigo
        assert ".cerrar()" in (RAIZ_REPO / "sky_claw" / "app_context.py").read_text(encoding="utf-8")
        assert ".cerrar()" in (RAIZ_REPO / "sky_claw" / "app" / "modes" / "telegram_mode.py").read_text(
            encoding="utf-8"
        )


# ---------------------------------------------------------------------------
# 7. Presentación completa, truncamiento fail-closed, transporte y cancelación (H-01)
# ---------------------------------------------------------------------------


def _presentacion_prueba(
    *,
    solicitud_id: str = "sol-h01",
    approval_seq: int = 1,
    digest: str = "digest-critico-al-final-de-presentacion",
    texto: str | None = None,
) -> owner_consent_module.PresentacionConsentimiento:
    cuerpo = texto if texto is not None else f"operation: INITIAL_MIGRATION\napproval_scope_digest: {digest}\n"
    return owner_consent_module.PresentacionConsentimiento(
        solicitud_id=solicitud_id,
        root_id="root-test",
        superficie=owner_consent_module.SuperficieConsentimiento.TELEGRAM,
        sesion="telegram:424242:424242",
        propietario="424242",
        mecanismo="telegram_private_chat",
        approval_id="apr-test",
        approval_seq=approval_seq,
        approval_scope_digest=digest,
        approval_provenance="hitl_telegram_private_chat",
        scope_payload={"operation": "INITIAL_MIGRATION"},
        ledger_revision_at_proposal=0,
        presentada_en_ns=1_000_000,
        texto=cuerpo,
    )


class TestPresentacionCompletaYEntregaFailClosed:
    @pytest.mark.asyncio
    async def test_presentacion_normal_incluye_todos_los_campos_y_digest(self, tmp_path: pathlib.Path) -> None:
        """AAA: una presentación normal se entrega íntegra en un solo mensaje con todos los campos y el digest."""
        # Arrange
        rig = RigStockManual(tmp_path, steam_activo=True)
        coord, _webhook, polling, sender, router = _construir_entorno(rig)
        try:
            # Act
            await polling._process_raw_update(_update_texto(700, "/gm_preparar"))
            await coord.esperar_idle()

            # Assert
            router.chat.assert_not_awaited()
            assert coord.tiene_solicitud_abierta is True
            assert coord._sesion_activa is not None
            pendientes = coord._sesion_activa.registro.pendientes()
            assert len(pendientes) == 1
            pres_original = pendientes[0]

            assert sender.send.await_count == 1
            call = sender.send.await_args_list[-1]
            texto_enviado = call.args[1]
            assert len(texto_enviado) <= _TELEGRAM_MAX_CHAR_RESUMEN
            assert "...</pre>" not in texto_enviado
            assert pres_original.solicitud_id in texto_enviado
            assert f"<code>{pres_original.approval_seq}</code>" in texto_enviado
            assert pres_original.approval_scope_digest in texto_enviado
            for linea in pres_original.texto.splitlines():
                if linea.strip():
                    assert html.escape(linea, quote=True) in texto_enviado
            assert "/gm_aprobar" in texto_enviado
            assert call.kwargs.get("reply_markup") is not None
        finally:
            await coord.cerrar()

    def test_formateador_presentacion_larga_rechaza_fail_closed_sin_truncar(self) -> None:
        """AAA (H-01 unit): superar el límite máximo rechaza fail-closed en lugar de truncar a 2.400 chars."""
        # Arrange
        digest = "digest-critico-al-final-de-presentacion"
        pres_larga = _presentacion_prueba(
            solicitud_id="sol-h01-larga",
            digest=digest,
            texto=("campo_largo: " + ("A" * 3700) + f"\napproval_scope_digest: {digest}\n"),
        )

        # Act & Assert
        with pytest.raises(EntregaPresentacionError):
            _formatear_mensaje_presentacion_desde_pres(pres_larga)

    @pytest.mark.asyncio
    async def test_presentacion_larga_no_trunca_ni_permite_aprobar_sin_digest_completo(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA (H-01 e2e): exceso de longitud falla cerrado, sin botones ni solicitud aprobable sin digest."""
        # Arrange
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        original_texto = owner_consent_module._texto_de_presentacion

        def _texto_extendido(scope: owner_consent_module.ApprovalScope) -> str:
            base = original_texto(scope)
            bloque_largo = "\n".join(f"campo_scope_extra_{idx:02d}: " + ("A" * 120) for idx in range(25))
            prefijo, sep, cola = base.partition("approval_scope_digest:")
            if sep:
                return f"{prefijo}{bloque_largo}\n{sep}{cola}"
            return f"{base}\n{bloque_largo}"

        monkeypatch.setattr(owner_consent_module, "_texto_de_presentacion", _texto_extendido)

        # Act: intento completo por Telegram con /gm_preparar
        coord, _webhook, polling, sender, _router = _construir_entorno(rig)
        try:
            await polling._process_raw_update(_update_texto(701, "/gm_preparar"))
            await coord.esperar_idle()

            # Assert fail-closed: nunca se enviaron botones aprobables ni quedó solicitud/autorización abierta
            assert coord.tiene_solicitud_abierta is False
            assert coord._sesion_activa is None
            assert coord._operacion_en_curso is False
            assert not list(issuances_state_dir(rig.storage).iterdir())
            autoridad = derivar_autoridad_aprobacion(rig.storage)
            assert autoridad.witnesses == ()
            assert autoridad.tombstones == ()

            llamadas_con_botones = [
                call for call in sender.send.await_args_list if call.kwargs.get("reply_markup") is not None
            ]
            assert llamadas_con_botones == []
            assert sender.send.await_count >= 1

            # Intento de aprobación posterior no muta el INI ni emite witness
            await polling._process_raw_update(_update_texto(702, "/gm_aprobar sol-inexistente"))
            await coord.esperar_idle()
            assert not list(issuances_state_dir(rig.storage).iterdir())
            evidencia_ini = leer_game_path_de_mo2(rig.mo2_active_global / "modorganizer.ini")
            assert pathlib.Path(evidencia_ini.path or "").resolve() == rig.manual_runtime.resolve()

            # Recuperabilidad del coordinador: restaurando longitud normal, /gm_preparar vuelve a operar
            monkeypatch.setattr(owner_consent_module, "_texto_de_presentacion", original_texto)
            await polling._process_raw_update(_update_texto(703, "/gm_preparar"))
            await coord.esperar_idle()
            assert coord.tiene_solicitud_abierta is True
        finally:
            await coord.cerrar()

    def test_presentacion_incompleta_sin_digest_o_campos_vacios_rechaza_fail_closed(self) -> None:
        """AAA: si faltan solicitud_id, texto o approval_scope_digest en el cuerpo, falla cerrado."""
        # Arrange
        base = _presentacion_prueba(solicitud_id="sol-ok", digest="abc123digest")
        incompletas = [
            dataclasses.replace(base, solicitud_id="   "),
            dataclasses.replace(base, texto="   "),
            dataclasses.replace(base, approval_scope_digest=""),
            dataclasses.replace(base, texto="operation: INITIAL_MIGRATION\n# digest ausente\n"),
        ]

        # Act & Assert
        for pres in incompletas:
            with pytest.raises(EntregaPresentacionError):
                _formatear_mensaje_presentacion_desde_pres(pres)

    @pytest.mark.parametrize(
        "efecto_envio",
        [
            TelegramSendError("caída de red Telegram"),
            TelegramRateLimitError("rate limit 429", retry_after=5.0),
            TelegramUploadTimeoutError("timeout subiendo presentación"),
            None,
        ],
    )
    @pytest.mark.asyncio
    async def test_error_transporte_y_retorno_invalido_en_entrega_no_dejan_solicitud_ni_autorizacion(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
        efecto_envio: object,
    ) -> None:
        """AAA: cualquier fallo de entrega (o respuesta inválida) cancela la solicitud y deja cero huérfanos."""
        # Arrange
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        sender = _crear_sender_simulado()

        async def _fallar_primero(
            chat_id: int, text: str, reply_markup: dict | None = None, **_kwargs: object
        ) -> object:
            if reply_markup is not None:
                if isinstance(efecto_envio, BaseException):
                    raise efecto_envio
                return efecto_envio
            return TelegramMessage(chat_id=chat_id, message_id=900)

        sender.send = AsyncMock(side_effect=_fallar_primero)
        coord, _webhook, polling, _sender, _router = _construir_entorno(rig, sender=sender)
        try:
            # Act
            await polling._process_raw_update(_update_texto(710, "/gm_preparar"))
            await coord.esperar_idle()

            # Assert: ninguna solicitud ni autorización queda abierta/huérfana
            assert coord.tiene_solicitud_abierta is False
            assert coord._sesion_activa is None
            assert coord._operacion_en_curso is False
            assert not list(issuances_state_dir(rig.storage).iterdir())
            autoridad = derivar_autoridad_aprobacion(rig.storage)
            assert autoridad.witnesses == ()
            assert autoridad.tombstones == ()

            # Recuperabilidad tras restablecer el transporte
            restaurado = _crear_sender_simulado()
            sender.send = restaurado.send
            await polling._process_raw_update(_update_texto(711, "/gm_preparar"))
            await coord.esperar_idle()
            assert coord.tiene_solicitud_abierta is True
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_cancelacion_en_entrega_no_deja_solicitud_abierta_ni_autorizacion(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: CancelledError y cierre del coordinador en plena entrega cancelan fail-closed sin huérfanos."""
        # Arrange (caso A: coroutine de envío cancelada)
        rig_a = RigStockManual(tmp_path / "caso_a", steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        sender_a = _crear_sender_simulado()

        async def _cancelar_envio(
            chat_id: int, text: str, reply_markup: dict | None = None, **_kwargs: object
        ) -> TelegramMessage:
            if reply_markup is not None:
                raise asyncio.CancelledError()
            return TelegramMessage(chat_id=chat_id, message_id=910)

        sender_a.send = AsyncMock(side_effect=_cancelar_envio)
        coord_a, _w_a, polling_a, _s_a, _r_a = _construir_entorno(rig_a, sender=sender_a)
        try:
            # Act A
            await polling_a._process_raw_update(_update_texto(720, "/gm_preparar"))
            await coord_a.esperar_idle()

            # Assert A
            assert coord_a.tiene_solicitud_abierta is False
            assert coord_a._sesion_activa is None
            assert coord_a._operacion_en_curso is False
            assert not list(issuances_state_dir(rig_a.storage).iterdir())
            assert derivar_autoridad_aprobacion(rig_a.storage).witnesses == ()
        finally:
            await coord_a.cerrar()

        # Arrange (caso B: envío colgado interrumpido por cerrar())
        rig_b = RigStockManual(tmp_path / "caso_b", steam_activo=True)
        sender_b = _crear_sender_simulado()
        entrega_iniciada = asyncio.Event()
        entrega_colgada = asyncio.Event()

        async def _envio_lento(
            chat_id: int, text: str, reply_markup: dict | None = None, **_kwargs: object
        ) -> TelegramMessage:
            if reply_markup is not None:
                entrega_iniciada.set()
                await entrega_colgada.wait()
            return TelegramMessage(chat_id=chat_id, message_id=920)

        sender_b.send = AsyncMock(side_effect=_envio_lento)
        coord_b, _w_b, polling_b, _s_b, _r_b = _construir_entorno(rig_b, sender=sender_b)
        try:
            # Act B: lanzar preparación y cerrar mientras _entregar espera en el event loop
            await polling_b._process_raw_update(_update_texto(721, "/gm_preparar"))
            await asyncio.wait_for(entrega_iniciada.wait(), timeout=5.0)
            await coord_b.cerrar()

            # Assert B: nada abierto ni huérfano tras cancelación por shutdown
            assert coord_b.tiene_solicitud_abierta is False
            assert coord_b._sesion_activa is None
            assert not list(issuances_state_dir(rig_b.storage).iterdir())
            assert derivar_autoridad_aprobacion(rig_b.storage).witnesses == ()
        finally:
            await coord_b.cerrar()


# ---------------------------------------------------------------------------
# 8. Alcance de EMISION_PRODUCTIVA_HABILITADA = False sobre recuperación (H-04)
# ---------------------------------------------------------------------------


class TestAlcanceBanderaProductivaYRecuperacion:
    @SOLO_WINDOWS
    @pytest.mark.asyncio
    async def test_reanudar_pre_pending_opera_con_bandera_false_pero_nueva_emision_sigue_bloqueada(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, exclusion_de_test: str
    ) -> None:
        """AAA (H-04): con bandera en False, /gm_reanudar pre-PENDING completa sobre witness ya consumido."""
        # Arrange: generar crash pre-PENDING histórico y cerrar explícitamente EMISION_PRODUCTIVA_HABILITADA = False
        rig = RigStockManual(tmp_path, steam_activo=True)
        tx_id = _simular_crash_pre_pending(rig, monkeypatch)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", False)
        assert approval_module.EMISION_PRODUCTIVA_HABILITADA is False

        coord, _webhook, polling, sender, _router = _construir_entorno(rig)
        try:
            # Act: diagnosticar y reanudar con bandera productiva en False
            await polling._process_raw_update(_update_texto(800, "/gm_estado"))
            await coord.esperar_idle()
            assert "reanudable" in sender.send.await_args_list[-1].args[1].casefold()

            await polling._process_raw_update(_update_texto(801, f"/gm_reanudar {tx_id}"))
            await coord.esperar_idle()

            # Assert: reanudación completó el switch usando la aprobación ya consumida
            evidencia_ini = leer_game_path_de_mo2(rig.mo2_active_global / "modorganizer.ini")
            assert pathlib.Path(evidencia_ini.path or "").resolve() == rig.clone_root.resolve()
            assert diagnosticar_estado_durable(rig.storage).estado is EstadoDurable.LIMPIO
            assert exclusion_de_test in {"real", "doble_posix"}
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_abandono_reconciliacion_revocacion_y_recovery_operan_con_bandera_false(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA (H-04): bandera False solo bloquea nuevas emisiones; abandono, recovery, reconciliación y revocación operan."""
        # Arrange: crash pre-PENDING y retorno explícito a EMISION_PRODUCTIVA_HABILITADA = False
        rig = RigStockManual(tmp_path, steam_activo=True)
        tx_id = _simular_crash_pre_pending(rig, monkeypatch)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", False)
        assert approval_module.EMISION_PRODUCTIVA_HABILITADA is False

        coord, _webhook, polling, sender, _router = _construir_entorno(rig)
        try:
            # Act 1: abandono autorizado por Telegram con bandera en False
            await polling._process_raw_update(_update_texto(810, f"/gm_abandonar {tx_id} rollback operativo"))
            await coord.esperar_idle()
            assert diagnosticar_estado_durable(rig.storage).estado is EstadoDurable.LIMPIO

            # Act 2: emisión previa no consumida puede revocarse con bandera en False
            rig_rev = RigStockManual(tmp_path / "rev_no_consumida", steam_activo=True)
            monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
            sesion_rev = SesionTransicionGoldenMaster(**_objetivo_desde_rig(rig_rev).to_sesion_kwargs())
            identidad_rev = verificar_identidad_telegram(
                {"from": {"id": OPERADOR}, "chat": {"id": OPERADOR, "type": "private"}},
                operador_configurado=OPERADOR,
            )
            sol_rev = sesion_rev.preparar(identidad=identidad_rev, entregar=lambda _p: None)
            cons_rev = sesion_rev.decidir_y_emitir(
                solicitud=sol_rev, decision=DecisionConsentimiento.APROBAR, identidad=identidad_rev
            )
            assert cons_rev is not None
            monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", False)
            witness_rev = derivar_autoridad_aprobacion(rig_rev.storage).witnesses[0]
            approval_module.revocar_aprobacion(
                rig_rev.storage,
                approval_id=witness_rev.approval_id,
                approval_seq=witness_rev.approval_seq,
                approval_scope_digest=witness_rev.approval_scope_digest,
                motivo="revocación con bandera cerrada",
            )
            assert len(derivar_autoridad_aprobacion(rig_rev.storage).tombstones) == 1

            # Act 3: primitivas durables de recovery/reconciliación operan con bandera en False
            rec_recovery = recovery_module.recuperar_transicion_interrumpida(rig.storage)
            assert rec_recovery.estado is recovery_module.EstadoRecuperacion.SIN_REGISTRO
            rec_journal = journal_module.reconciliar_journal(rig.storage)
            assert rec_journal.veredicto is not None
            rec_aprob = approval_module.reconciliar_aprobacion(rig.storage)
            assert rec_aprob.veredicto is not None

            # Act 4: emisión nueva por Telegram sigue bloqueada fail-closed con bandera en False
            antes = derivar_autoridad_aprobacion(rig.storage)
            await polling._process_raw_update(_update_texto(811, "/gm_preparar"))
            await coord.esperar_idle()
            cb_data, msg_id, _sol_id = _extraer_token_de_ultimo_envio(sender, "approve")
            await polling._process_raw_update(_update_callback(812, cb_data, message_id=msg_id))
            await coord.esperar_idle()

            despues = derivar_autoridad_aprobacion(rig.storage)
            assert len(despues.witnesses) == len(antes.witnesses)
            assert "EMISION_PRODUCTIVA_HABILITADA = False" in sender.send.await_args_list[-1].args[1]
        finally:
            await coord.cerrar()


# ---------------------------------------------------------------------------
# 9. Auditoría adversarial: timeout/cancelación, bots, recarga y AppContext
# ---------------------------------------------------------------------------


class TestAuditoriaAdversarialTransporte:
    @pytest.mark.asyncio
    async def test_timeout_en_entrega_cancela_coro_en_vuelo_y_no_entrega_botones_tardios(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: si _entregar vence por delivery_timeout, cancela la coroutine de envío sin botones tardíos."""
        # Arrange
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        sender = _crear_sender_simulado()
        cancelada = asyncio.Event()
        cleanup_drenado = asyncio.Event()
        entregado_tarde = asyncio.Event()

        async def _send_lento(
            chat_id: int, text: str, reply_markup: dict | None = None, **_kw: object
        ) -> TelegramMessage:
            if reply_markup is not None:
                try:
                    await asyncio.sleep(0.5)
                except asyncio.CancelledError:
                    cancelada.set()
                    await asyncio.sleep(0.03)
                    cleanup_drenado.set()
                    raise
                entregado_tarde.set()
            return TelegramMessage(chat_id=chat_id, message_id=850)

        sender.send = AsyncMock(side_effect=_send_lento)
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=OPERADOR,
            objetivo=_objetivo_desde_rig(rig),
            delivery_timeout=0.05,
        )
        try:
            # Act
            await coord.procesar_actualizacion(_update_texto(900, "/gm_preparar"))

            # Assert inmediato: el worker canceló Y drenó el cleanup async antes de liberar single-flight
            assert cancelada.is_set(), "timeout en _entregar debe cancelar fut para no entregar botones tardíos"
            assert cleanup_drenado.is_set(), "el envío cancelado debe drenarse antes de retirar el futuro y retornar"
            assert not coord._entregas_en_vuelo
            await asyncio.sleep(0.1)
            assert not entregado_tarde.is_set()
            assert coord.tiene_solicitud_abierta is False
            assert coord._operacion_en_curso is False
            assert derivar_autoridad_aprobacion(rig.storage).witnesses == ()
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_timeout_con_carrera_de_envio_completado_retira_botones_y_rechaza_aprobacion(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: si sendMessage terminó justo al vencer el timeout, se invalidan token y botones emitidos."""
        # Arrange
        import sky_claw.app.comms.golden_master_hitl as gm_mod

        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        sender = _crear_sender_simulado()
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=OPERADOR,
            objetivo=_objetivo_desde_rig(rig),
            delivery_timeout=1.0,
        )
        real_rcts = gm_mod.asyncio.run_coroutine_threadsafe

        class _FutCarreraTimeout:
            def __init__(self, inner: object) -> None:
                self._inner = inner

            def cancel(self) -> bool:
                return self._inner.cancel()  # type: ignore[attr-defined]

            def done(self) -> bool:
                return self._inner.done()  # type: ignore[attr-defined]

            def cancelled(self) -> bool:
                return self._inner.cancelled()  # type: ignore[attr-defined]

            def exception(self, timeout: float | None = None) -> BaseException | None:
                return self._inner.exception(timeout=timeout)  # type: ignore[attr-defined]

            def result(self, timeout: float | None = None) -> object:
                if timeout == 0:
                    return self._inner.result(timeout=0)  # type: ignore[attr-defined]
                # Simula la ventana exacta donde sendMessage ya devolvió message_id pero el caller ve TimeoutError.
                self._inner.result(timeout=5.0)  # type: ignore[attr-defined]
                raise TimeoutError("ventana de timeout tras enviar")

        monkeypatch.setattr(
            gm_mod.asyncio, "run_coroutine_threadsafe", lambda coro, loop: _FutCarreraTimeout(real_rcts(coro, loop))
        )

        try:
            # Act
            await coord.procesar_actualizacion(_update_texto(901, "/gm_preparar"))
            cb_tardio, msg_id, _sol_id = _extraer_token_de_ultimo_envio(sender, "approve")

            # Assert: botones eliminados (reply_markup=None) y aprobación posterior imposible
            sender.edit_message.assert_awaited()
            edit_call = sender.edit_message.await_args_list[-1]
            assert edit_call.args[1] == msg_id
            assert edit_call.kwargs.get("reply_markup") is None

            await coord.procesar_actualizacion(_update_callback(902, cb_tardio, message_id=msg_id))
            assert coord.tiene_solicitud_abierta is False
            assert derivar_autoridad_aprobacion(rig.storage).witnesses == ()
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_cancelar_tarea_durante_entrega_colgada_desbloquea_rapido(self, tmp_path: pathlib.Path) -> None:
        """AAA: cancelar la Task durante _entregar colgado aborta la entrega sin esperar 20s de delivery_timeout."""
        # Arrange
        rig = RigStockManual(tmp_path, steam_activo=True)
        sender = _crear_sender_simulado()
        envio_iniciado = asyncio.Event()
        envio_cancelado = asyncio.Event()

        async def _send_colgado(
            chat_id: int, text: str, reply_markup: dict | None = None, **_kw: object
        ) -> TelegramMessage:
            if reply_markup is not None:
                envio_iniciado.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    envio_cancelado.set()
                    raise
            return TelegramMessage(chat_id=chat_id, message_id=860)

        sender.send = AsyncMock(side_effect=_send_colgado)
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=OPERADOR,
            objetivo=_objetivo_desde_rig(rig),
            delivery_timeout=20.0,
        )
        try:
            # Act
            tarea = asyncio.create_task(coord.procesar_actualizacion(_update_texto(903, "/gm_preparar")))
            await asyncio.wait_for(envio_iniciado.wait(), timeout=5.0)
            tarea.cancel()

            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(tarea, timeout=5.0)

            # Assert
            assert envio_cancelado.is_set()
            assert coord.tiene_solicitud_abierta is False
            assert coord._operacion_en_curso is False
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_rechaza_bots_spoof_is_bot_via_bot_ediciones_y_envoltorio_malformado(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: rechaza from.is_bot (incluidos no-bool), via_bot, edited/channel/business updates y envoltorio roto."""
        # Arrange
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        coord, webhook, _polling, sender, _router = _construir_entorno(rig)
        try:
            await webhook.process_update(_update_texto(910, "/gm_preparar"))
            await coord.esperar_idle()
            cb_approve, msg_id, solicitud_id = _extraer_token_de_ultimo_envio(sender, "approve")
            cb_deny, _msg_id2, _ = _extraer_token_de_ultimo_envio(sender, "deny")

            ataques: list[object] = [
                # Remitente bot explícito o is_bot spoofeado en texto y en callback
                {
                    "update_id": 911,
                    "message": {
                        "message_id": 1,
                        "from": {"id": OPERADOR, "is_bot": True},
                        "chat": {"id": OPERADOR, "type": "private"},
                        "text": f"/gm_aprobar {solicitud_id}",
                    },
                },
                {
                    "update_id": 912,
                    "message": {
                        "message_id": 2,
                        "from": {"id": OPERADOR, "is_bot": "false"},
                        "chat": {"id": OPERADOR, "type": "private"},
                        "text": f"/gm_aprobar {solicitud_id}",
                    },
                },
                {
                    "update_id": 913,
                    "message": {
                        "message_id": 3,
                        "from": {"id": OPERADOR, "is_bot": 1},
                        "chat": {"id": OPERADOR, "type": "private"},
                        "text": f"/gm_aprobar {solicitud_id}",
                    },
                },
                _update_callback(
                    914,
                    cb_approve,
                    message_id=msg_id,
                    extra_query={"from": {"id": OPERADOR, "is_bot": True}},
                ),
                _update_callback(
                    915,
                    cb_approve,
                    message_id=msg_id,
                    extra_query={"from": {"id": OPERADOR, "is_bot": "false"}},
                ),
                # Comando mediado por inline bot (via_bot)
                _update_texto(
                    916,
                    f"/gm_aprobar {solicitud_id}",
                    extra_msg={"via_bot": {"id": 777, "is_bot": True}},
                ),
                # Ediciones / posts de canal / mensajes de negocio
                {
                    "update_id": 917,
                    "edited_message": {
                        "message_id": 4,
                        "from": {"id": OPERADOR, "is_bot": False},
                        "chat": {"id": OPERADOR, "type": "private"},
                        "text": f"/gm_aprobar {solicitud_id}",
                    },
                },
                {
                    "update_id": 918,
                    "channel_post": {
                        "message_id": 5,
                        "from": {"id": OPERADOR, "is_bot": False},
                        "chat": {"id": OPERADOR, "type": "private"},
                        "text": f"/gm_aprobar {solicitud_id}",
                    },
                },
                # Contenedor message malformado con atributos suplantados en la raíz
                {
                    "update_id": 919,
                    "message": "corrupto",
                    "from": {"id": OPERADOR, "is_bot": False},
                    "chat": {"id": OPERADOR, "type": "private"},
                    "text": f"/gm_aprobar {solicitud_id}",
                },
                # Update no-Mapping pasado directo al coordinador
                "update-invalido",
            ]

            # Act
            for ataque in ataques:
                if isinstance(ataque, dict):
                    await webhook.process_update(ataque)
                await coord.procesar_actualizacion(ataque)  # type: ignore[arg-type]
                await coord.esperar_idle()

            # Assert: ninguno aprobó ni cerró la sesión legítima abierta
            assert not list(issuances_state_dir(rig.storage).iterdir())
            assert coord.tiene_solicitud_abierta is True

            # Control positivo Telegram real: en un callback real, message.from IS nuestro bot (is_bot=True),
            # mientras que callback_query.from ES el operador humano (is_bot=False). Debe seguir funcionando.
            await webhook.process_update(
                _update_callback(
                    920,
                    cb_deny,
                    message_id=msg_id,
                    extra_query={"from": {"id": OPERADOR, "is_bot": False}},
                    extra_msg={"from": {"id": 888999, "is_bot": True}},
                )
            )
            await coord.esperar_idle()
            assert coord.tiene_solicitud_abierta is False
            assert not list(issuances_state_dir(rig.storage).iterdir())
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_actualizar_transporte_bloquea_admision_durante_recarga_y_app_context_stop_cierra_reload(
        self, tmp_path: pathlib.Path
    ) -> None:
        """AAA: actualizar_transporte no admite requests con operador viejo mid-reload y AppContext.stop() cierra lo recargado."""
        import argparse

        from sky_claw.app_context import AppContext

        rig = RigStockManual(tmp_path, steam_activo=True)
        sender_a = _crear_sender_simulado()
        edit_entro = asyncio.Event()
        liberar_edit = asyncio.Event()

        async def _edit_lento(*_args: object, **_kwargs: object) -> None:
            edit_entro.set()
            await asyncio.wait_for(liberar_edit.wait(), timeout=5.0)

        sender_a.edit_message = AsyncMock(side_effect=_edit_lento)
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender_a,
            operador_autorizado=OPERADOR,
            objetivo=_objetivo_desde_rig(rig),
        )
        # 1) Bloqueo mid-reload
        await coord.procesar_actualizacion(_update_texto(930, "/gm_preparar"))
        assert coord.tiene_solicitud_abierta is True

        sender_b = _crear_sender_simulado()
        recarga = asyncio.create_task(coord.actualizar_transporte(sender=sender_b, operador_autorizado=None))
        try:
            await asyncio.wait_for(edit_entro.wait(), timeout=5.0)
            # Mientras edit_message de la recarga sigue en vuelo, NO debe admitir comandos para el operador anterior
            tarea_tardia = await coord.iniciar_comando(_update_texto(931, "/gm_estado"))
            assert tarea_tardia is None
        finally:
            liberar_edit.set()
        await asyncio.wait_for(recarga, timeout=5.0)

        # 2) AppContext.stop() cierra polling y coordinador agregados tras hot-reload (sin start_full con token)
        args = argparse.Namespace(
            db_path=str(tmp_path / "app.db"),
            mo2_root=tmp_path / "MO2",
            staging_dir=tmp_path / "staging",
            provider="ollama",
            operator_chat_id=None,
            loot_exe=None,
            install_dir=None,
            mode="cli",
        )
        ctx = AppContext(args)
        fake_polling = MagicMock()
        fake_polling.stop = AsyncMock()
        ctx.polling = fake_polling
        ctx.golden_master_coordinator = coord

        await ctx.stop()
        fake_polling.stop.assert_awaited_once()
        assert coord._cerrado is True
        assert ctx.polling is None
        assert ctx.golden_master_coordinator is None

        # 3) Si el polling ya estaba registrado en startup cleanup, stop() no lo detiene dos veces
        polling_registrado = MagicMock()
        polling_registrado.stop = AsyncMock()
        ctx._push_startup_cleanup(ctx._stop_polling, polling_registrado)
        ctx.polling = polling_registrado
        ctx._cleanup_polling_registrado = polling_registrado
        await ctx.stop()
        polling_registrado.stop.assert_awaited_once()
        assert ctx.polling is None

    @pytest.mark.asyncio
    async def test_frontend_bridge_reload_crea_primer_coordinador_y_app_context_stop_lo_drena_antes_de_red(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: si arranca sin token y FrontendBridge._reload_telegram crea el primer coordinador, stop() cierra en orden LIFO."""
        import argparse
        from types import SimpleNamespace

        from sky_claw.app.comms.frontend_bridge import FrontendBridge
        from sky_claw.app.comms.telegram_polling import TelegramPolling
        from sky_claw.app_context import AppContext

        rig = RigStockManual(tmp_path, steam_activo=True)
        args = argparse.Namespace(
            db_path=str(tmp_path / "app.db"),
            mo2_root=tmp_path / "MO2",
            staging_dir=tmp_path / "staging",
            provider="ollama",
            operator_chat_id=None,
            loot_exe=None,
            install_dir=None,
            mode="cli",
        )
        ctx = AppContext(args)
        ctx.config_path = tmp_path / "config.toml"
        ctx.router = MagicMock()
        ctx.hitl = MagicMock()
        ctx.network = MagicMock(gateway=MagicMock(), session=MagicMock())
        ctx._golden_master_objetivo = _objetivo_desde_rig(rig)

        eventos: list[str] = []
        red_abierta = True

        async def _cerrar_red() -> None:
            nonlocal red_abierta
            red_abierta = False
            eventos.append("network_close")

        ctx._push_startup_cleanup(_cerrar_red)

        async def _send_ok(chat_id: int, text: str, reply_markup: dict | None = None, **_kw: object) -> TelegramMessage:
            assert red_abierta is True
            return TelegramMessage(chat_id=chat_id, message_id=951)

        async def _edit_ok(*_args: object, **_kwargs: object) -> bool:
            assert red_abierta is True, "cerrar coordinador debe limpiar botones con red aun abierta"
            eventos.append("gm_edit")
            return True

        monkeypatch.setattr("sky_claw.app.comms.telegram_sender.TelegramSender.send", AsyncMock(side_effect=_send_ok))
        monkeypatch.setattr(
            "sky_claw.app.comms.telegram_sender.TelegramSender.edit_message",
            AsyncMock(side_effect=_edit_ok),
        )
        monkeypatch.setattr(TelegramPolling, "start", AsyncMock())

        async def _stop_poll(self_poll: object) -> None:
            assert red_abierta is True
            eventos.append("polling_stop")

        monkeypatch.setattr(TelegramPolling, "stop", _stop_poll)

        bridge = FrontendBridge(ctx.router, ctx.network.session, SimpleNamespace(), ctx)
        ok = await bridge._reload_telegram("123456:TESTTOKEN", str(OPERADOR))
        assert ok is True
        coord = ctx.golden_master_coordinator
        assert coord is not None

        await coord.procesar_actualizacion(_update_texto(940, "/gm_preparar"))
        assert coord.tiene_solicitud_abierta is True

        await ctx.stop()
        assert eventos == ["polling_stop", "gm_edit", "network_close"]
        assert coord._cerrado is True
        assert ctx.polling is None
        assert ctx.golden_master_coordinator is None


class TestP2ResidualDrenadoEntrega:
    """Reproducción y regresión del drenado real de entregas canceladas en `_cancelar_y_drenar`."""

    @staticmethod
    def _extraer_callback_de_prompt(sender: MagicMock, accion: str = "approve") -> str:
        """Extrae `callback_data` del último envío con teclado inline (ignorando avisos de texto)."""
        con_teclado = [c for c in sender.send.await_args_list if c.kwargs.get("reply_markup") is not None]
        assert con_teclado, "debió haberse emitido al menos un prompt con inline_keyboard"
        markup = con_teclado[-1].kwargs["reply_markup"]
        for boton in markup["inline_keyboard"][0]:
            cb = str(boton["callback_data"])
            if cb.startswith(f"gm:{accion}:"):
                return cb
        raise AssertionError(f"no se encontró acción {accion!r} en inline_keyboard")

    @pytest.mark.asyncio
    async def test_timeout_cleanup_mayor_a_medio_segundo_retiene_entregas_y_single_flight(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: cleanup >0.5s tras CancelledError mantiene `_entregas_en_vuelo` y bloquea single-flight hasta terminar."""
        # Arrange
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        sender = _crear_sender_simulado()
        cancelada = asyncio.Event()
        liberar_cleanup = asyncio.Event()
        cleanup_finalizado = asyncio.Event()
        prompts_enviados = 0

        async def _send_con_cleanup_largo(
            chat_id: int, text: str, reply_markup: dict | None = None, **_kwargs: object
        ) -> TelegramMessage:
            nonlocal prompts_enviados
            if reply_markup is None:
                return TelegramMessage(chat_id=chat_id, message_id=9100)
            prompts_enviados += 1
            if prompts_enviados == 1:
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    cancelada.set()
                    await asyncio.sleep(0.65)
                    await liberar_cleanup.wait()
                    cleanup_finalizado.set()
                    raise
            msg = TelegramMessage(chat_id=chat_id, message_id=9100 + prompts_enviados)
            sender._mensajes_enviados.append(msg)
            return msg

        sender.send = AsyncMock(side_effect=_send_con_cleanup_largo)
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=OPERADOR,
            objetivo=_objetivo_desde_rig(rig),
            delivery_timeout=0.05,
        )
        try:
            # Act: timeout tras 0.05s cancela el envío; el cleanup dura >0.5s y sigue vivo al volver la tarea
            tarea = await coord.iniciar_comando(_update_texto(1001, "/gm_preparar"))
            assert tarea is not None
            await asyncio.wait_for(cancelada.wait(), timeout=5.0)
            await asyncio.wait_for(tarea, timeout=5.0)

            # Assert durante cleanup vivo: la propiedad del envío y single-flight siguen activos
            assert not cleanup_finalizado.is_set()
            assert bool(coord._entregas_en_vuelo) is True

            await coord.procesar_actualizacion(_update_texto(1002, "/gm_preparar"))
            assert prompts_enviados == 1

            # Liberamos el cleanup real y comprobamos liberación limpia y apertura posterior
            liberar_cleanup.set()
            await asyncio.wait_for(cleanup_finalizado.wait(), timeout=5.0)
            await coord.esperar_idle()

            assert not coord._entregas_en_vuelo
            await coord.procesar_actualizacion(_update_texto(1003, "/gm_preparar"))
            assert prompts_enviados == 2
            assert coord.tiene_solicitud_abierta is True
        finally:
            liberar_cleanup.set()
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_timeout_coro_suprime_cancelacion_neutraliza_mensaje_tardio_con_botones(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: si send() suprime CancelledError y retorna TelegramMessage tardío, se retiran botones y token."""
        # Arrange
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        sender = _crear_sender_simulado()
        cancelaciones = 0
        permitir_retorno_tardio = asyncio.Event()
        retorno_tardio_emitido = asyncio.Event()

        async def _send_suprime_cancelacion(
            chat_id: int, text: str, reply_markup: dict | None = None, **_kwargs: object
        ) -> TelegramMessage:
            nonlocal cancelaciones
            if reply_markup is None:
                return TelegramMessage(chat_id=chat_id, message_id=9200)
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelaciones += 1
                await permitir_retorno_tardio.wait()
                retorno_tardio_emitido.set()
                msg = TelegramMessage(chat_id=chat_id, message_id=999)
                sender._mensajes_enviados.append(msg)
                return msg
            raise AssertionError("debió recibir CancelledError")

        sender.send = AsyncMock(side_effect=_send_suprime_cancelacion)
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=OPERADOR,
            objetivo=_objetivo_desde_rig(rig),
            delivery_timeout=0.05,
        )
        try:
            # Act: timeout vence mientras la coroutine suprime cancelación y aún no retorna
            await coord.procesar_actualizacion(_update_texto(1010, "/gm_preparar"))
            cb_tardio = self._extraer_callback_de_prompt(sender, "approve")

            assert cancelaciones == 1
            assert not retorno_tardio_emitido.is_set()
            assert bool(coord._entregas_en_vuelo) is True

            permitir_retorno_tardio.set()
            await asyncio.wait_for(retorno_tardio_emitido.wait(), timeout=5.0)
            await coord.esperar_idle()

            # Assert: botones tardíos removidos y aprobación posterior imposible
            assert not coord._entregas_en_vuelo
            ediciones_999 = [c for c in sender.edit_message.await_args_list if c.args[1] == 999]
            assert ediciones_999, "el TelegramMessage tardío debe editarse para retirar sus botones inline"
            assert ediciones_999[-1].kwargs.get("reply_markup") is None

            await coord.procesar_actualizacion(_update_callback(1011, cb_tardio, message_id=999))
            assert coord.tiene_solicitud_abierta is False
            assert derivar_autoridad_aprobacion(rig.storage).witnesses == ()
        finally:
            permitir_retorno_tardio.set()
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_cerrar_con_cleanup_largo_y_supresion_neutraliza_botones_post_cierre(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: cerrar() espera terminación acotada >0.5s y neutraliza cualquier TelegramMessage tardío."""
        # Arrange
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        sender = _crear_sender_simulado()
        en_send = asyncio.Event()
        entregado_tardio = asyncio.Event()

        async def _send_cleanup_y_suprime(
            chat_id: int, text: str, reply_markup: dict | None = None, **_kwargs: object
        ) -> TelegramMessage:
            if reply_markup is None:
                return TelegramMessage(chat_id=chat_id, message_id=9300)
            en_send.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                await asyncio.sleep(0.65)
                entregado_tardio.set()
                msg = TelegramMessage(chat_id=chat_id, message_id=998)
                sender._mensajes_enviados.append(msg)
                return msg
            raise AssertionError("debió recibir CancelledError al cerrar")

        sender.send = AsyncMock(side_effect=_send_cleanup_y_suprime)
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=OPERADOR,
            objetivo=_objetivo_desde_rig(rig),
            delivery_timeout=5.0,
        )
        try:
            # Act
            tarea = await coord.iniciar_comando(_update_texto(1020, "/gm_preparar"))
            assert tarea is not None
            await asyncio.wait_for(en_send.wait(), timeout=5.0)
            await coord.cerrar()
            cb_tardio = self._extraer_callback_de_prompt(sender, "approve")

            # Assert
            assert entregado_tardio.is_set() is True
            assert not coord._entregas_en_vuelo
            ediciones_998 = [c for c in sender.edit_message.await_args_list if c.args[1] == 998]
            assert ediciones_998, "cerrar() no puede dejar un mensaje tardío con botones vivos"
            assert ediciones_998[-1].kwargs.get("reply_markup") is None

            await coord.procesar_actualizacion(_update_callback(1021, cb_tardio, message_id=998))
            assert coord.tiene_solicitud_abierta is False
            assert derivar_autoridad_aprobacion(rig.storage).witnesses == ()
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_hot_reload_espera_terminacion_real_y_neutraliza_con_sender_anterior(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: actualizar_transporte() espera el drenado >0.5s y retira botones usando el sender original."""
        # Arrange
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        sender_a = _crear_sender_simulado()
        sender_b = _crear_sender_simulado()
        en_send_a = asyncio.Event()
        sender_a_terminado = asyncio.Event()

        async def _send_a_lento_con_supresion(
            chat_id: int, text: str, reply_markup: dict | None = None, **_kwargs: object
        ) -> TelegramMessage:
            if reply_markup is None:
                return TelegramMessage(chat_id=chat_id, message_id=9400)
            en_send_a.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                await asyncio.sleep(0.65)
                sender_a_terminado.set()
                msg = TelegramMessage(chat_id=chat_id, message_id=777)
                sender_a._mensajes_enviados.append(msg)
                return msg
            raise AssertionError("debió recibir CancelledError por timeout")

        sender_a.send = AsyncMock(side_effect=_send_a_lento_con_supresion)
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender_a,
            operador_autorizado=OPERADOR,
            objetivo=_objetivo_desde_rig(rig),
            delivery_timeout=0.05,
        )
        try:
            # Act
            prep_task = await coord.iniciar_comando(_update_texto(1030, "/gm_preparar"))
            assert prep_task is not None
            await asyncio.wait_for(en_send_a.wait(), timeout=5.0)
            reload_task = asyncio.create_task(
                coord.actualizar_transporte(sender=sender_b, operador_autorizado=OPERADOR)
            )
            await asyncio.wait_for(reload_task, timeout=5.0)
            await asyncio.wait_for(prep_task, timeout=5.0)
            cb_tardio = self._extraer_callback_de_prompt(sender_a, "approve")

            # Assert: la recarga no cambió el transporte antes de que terminara sender_a y limpió 777 con sender_a
            assert sender_a_terminado.is_set() is True
            assert not coord._entregas_en_vuelo
            ediciones_777 = [c for c in sender_a.edit_message.await_args_list if c.args[1] == 777]
            assert ediciones_777, "los botones emitidos por sender_a deben retirarse con sender_a"
            assert ediciones_777[-1].kwargs.get("reply_markup") is None
            assert sender_b.send.await_count == 0
            assert sender_b.edit_message.await_count == 0

            await coord.procesar_actualizacion(_update_callback(1031, cb_tardio, message_id=777))
            assert coord.tiene_solicitud_abierta is False
            assert derivar_autoridad_aprobacion(rig.storage).witnesses == ()
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_cerrar_drenado_acotado_cuando_coro_cuelga_conserva_propiedad_y_neutraliza_al_desbloquear(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: si send() queda colgada indefinidamente, cerrar() es acotado y la propiedad sigue viva hasta salir."""
        # Arrange
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        sender = _crear_sender_simulado()
        en_send = asyncio.Event()
        liberar_cuelgue = asyncio.Event()
        finalizado = asyncio.Event()

        async def _send_colgada_indefinida(
            chat_id: int, text: str, reply_markup: dict | None = None, **_kwargs: object
        ) -> TelegramMessage:
            if reply_markup is None:
                return TelegramMessage(chat_id=chat_id, message_id=9500)
            en_send.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                await liberar_cuelgue.wait()
                finalizado.set()
                msg = TelegramMessage(chat_id=chat_id, message_id=997)
                sender._mensajes_enviados.append(msg)
                return msg
            raise AssertionError("debió recibir CancelledError al cerrar")

        sender.send = AsyncMock(side_effect=_send_colgada_indefinida)
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=OPERADOR,
            objetivo=_objetivo_desde_rig(rig),
            delivery_timeout=5.0,
            drain_timeout=0.3,
        )
        try:
            # Act
            tarea = await coord.iniciar_comando(_update_texto(1040, "/gm_preparar"))
            assert tarea is not None
            await asyncio.wait_for(en_send.wait(), timeout=5.0)
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            await asyncio.wait_for(coord.cerrar(), timeout=5.0)
            transcurrido = loop.time() - t0
            cb_tardio = self._extraer_callback_de_prompt(sender, "approve")

            # Assert: cerrar() estuvo acotado (~drain_timeout) y no vació el registro antes de terminar la coro
            assert transcurrido < 1.5
            assert not finalizado.is_set()
            assert bool(coord._entregas_en_vuelo) is True

            # Cuando el transporte colgado finalmente retorna tardío, limpia botones y suelta la propiedad
            liberar_cuelgue.set()
            await asyncio.wait_for(finalizado.wait(), timeout=5.0)
            await coord.esperar_idle()
            assert not coord._entregas_en_vuelo
            ediciones_997 = [c for c in sender.edit_message.await_args_list if c.args[1] == 997]
            assert ediciones_997
            assert ediciones_997[-1].kwargs.get("reply_markup") is None

            await coord.procesar_actualizacion(_update_callback(1041, cb_tardio, message_id=997))
            assert derivar_autoridad_aprobacion(rig.storage).witnesses == ()
        finally:
            liberar_cuelgue.set()
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_superar_drain_timeout_en_reload_mantiene_single_flight_y_neutraliza_tardio(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: incluso superando drain_timeout, single-flight sigue cerrado hasta terminación real."""
        # Arrange: cleanup controlado de sender_a excede explícitamente drain_timeout=0.3s
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        sender_a = _crear_sender_simulado()
        sender_b = _crear_sender_simulado()
        cancelada_a = asyncio.Event()
        liberar_a = asyncio.Event()
        terminado_a = asyncio.Event()

        async def _send_a_mas_largo_que_drain(
            chat_id: int, text: str, reply_markup: dict | None = None, **_kwargs: object
        ) -> TelegramMessage:
            if reply_markup is None:
                return TelegramMessage(chat_id=chat_id, message_id=9600)
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelada_a.set()
                await liberar_a.wait()
                terminado_a.set()
                msg = TelegramMessage(chat_id=chat_id, message_id=888)
                sender_a._mensajes_enviados.append(msg)
                return msg
            raise AssertionError("debió recibir CancelledError")

        sender_a.send = AsyncMock(side_effect=_send_a_mas_largo_que_drain)
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender_a,
            operador_autorizado=OPERADOR,
            objetivo=_objetivo_desde_rig(rig),
            delivery_timeout=0.05,
            drain_timeout=0.3,
        )
        try:
            # Act
            prep = await coord.iniciar_comando(_update_texto(1050, "/gm_preparar"))
            assert prep is not None
            await asyncio.wait_for(cancelada_a.wait(), timeout=5.0)
            await asyncio.wait_for(
                coord.actualizar_transporte(sender=sender_b, operador_autorizado=OPERADOR),
                timeout=5.0,
            )

            # Assert mid-flight: drain_timeout venció pero sender_a sigue vivo => single-flight cerrado también para sender_b y /gm_estado
            assert not terminado_a.is_set()
            assert bool(coord._entregas_en_vuelo) is True

            await coord.procesar_actualizacion(_update_texto(1051, "/gm_preparar"))
            await coord.procesar_actualizacion(_update_texto(1052, "/gm_estado"))
            assert not [c for c in sender_b.send.await_args_list if c.kwargs.get("reply_markup") is not None]
            assert any("en curso" in c.args[1] for c in sender_b.send.await_args_list)

            # Liberamos sender_a: retira botones 888 usando sender_a (no sender_b) y abre single-flight
            liberar_a.set()
            await asyncio.wait_for(terminado_a.wait(), timeout=5.0)
            await coord.esperar_idle()
            assert not coord._entregas_en_vuelo
            ediciones_888 = [c for c in sender_a.edit_message.await_args_list if c.args[1] == 888]
            assert ediciones_888
            assert ediciones_888[-1].kwargs.get("reply_markup") is None
            assert sender_b.edit_message.await_count == 0

            await coord.procesar_actualizacion(_update_texto(1053, "/gm_preparar"))
            prompts_b = [c for c in sender_b.send.await_args_list if c.kwargs.get("reply_markup") is not None]
            assert len(prompts_b) == 1
            assert coord.tiene_solicitud_abierta is True
        finally:
            liberar_a.set()
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_cerrar_con_runtime_error_de_sesion_cerrada_cierra_executor(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: RuntimeError ('Session is closed') al editar/enviar no debe filtrar executor ni dejar Tasks sin recuperar."""
        # Arrange
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        coord, webhook, _polling, sender, _router = _construir_entorno(rig)
        try:
            await coord.procesar_actualizacion(_update_texto(1060, "/gm_preparar"))
            assert coord.tiene_solicitud_abierta is True

            # Simulamos sesión aiohttp ya cerrada antes de llamar cerrar()
            sender.edit_message = AsyncMock(side_effect=RuntimeError("Session is closed"))
            sender.send = AsyncMock(side_effect=RuntimeError("Session is closed"))

            # Disparamos un callback malformado o estado vía webhook y cerramos
            await webhook.handle_update(_update_texto(1061, "/gm_estado"))
            await coord.esperar_idle()
            await coord.cerrar()

            # Assert: cerrar() completó, descartó solicitud y apagó el ThreadPoolExecutor
            assert coord.tiene_solicitud_abierta is False
            assert coord._executor is None
        finally:
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_cerrar_permanece_acotado_ante_edit_message_colgado(self, tmp_path: pathlib.Path) -> None:
        """AAA: aunque invalidar la sesión abierta cuelgue en edit_message, cerrar() queda acotado a drain_timeout."""
        # Arrange
        rig = RigStockManual(tmp_path, steam_activo=True)
        sender = _crear_sender_simulado()
        soltar_edit = asyncio.Event()

        async def _edit_lento(*_args: object, **_kwargs: object) -> None:
            await soltar_edit.wait()

        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=OPERADOR,
            objetivo=_objetivo_desde_rig(rig),
            drain_timeout=0.3,
        )
        try:
            await coord.procesar_actualizacion(_update_texto(1070, "/gm_preparar"))
            assert coord.tiene_solicitud_abierta is True
            sender.edit_message = AsyncMock(side_effect=_edit_lento)

            # Act
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            await asyncio.wait_for(coord.cerrar(), timeout=5.0)
            duracion = loop.time() - t0

            # Assert
            assert duracion < 1.5
            assert coord.tiene_solicitud_abierta is False
            assert coord._executor is None
        finally:
            soltar_edit.set()
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_cerrar_concurrente_durante_callback_aborta_antes_de_mutar_en_worker(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AAA: cerrar() mientras espera red previo al worker aborta antes de invocar decidir_y_emitir()."""
        # Arrange
        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        sender = _crear_sender_simulado()
        llamadas_worker: list[str] = []
        edit_en_vuelo = asyncio.Event()
        soltar_edit = asyncio.Event()

        async def _edit_pausado(chat_id: int, message_id: int, text: str, reply_markup: dict | None = None) -> None:
            if "Procesando" in text:
                edit_en_vuelo.set()
                await soltar_edit.wait()

        monkeypatch.setattr(
            SesionTransicionGoldenMaster,
            "decidir_y_emitir",
            lambda self, **_kw: llamadas_worker.append("muto"),
        )
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=OPERADOR,
            objetivo=_objetivo_desde_rig(rig),
            drain_timeout=0.5,
        )
        try:
            await coord.procesar_actualizacion(_update_texto(1080, "/gm_preparar"))
            cb_aprobar, msg_id, _sol_id = _extraer_token_de_ultimo_envio(sender, "approve")
            sender.edit_message = AsyncMock(side_effect=_edit_pausado)

            # Act: dispara callback y cierra justo antes de que el callback entre al worker
            cb_task = await coord.iniciar_callback(_update_callback(1081, cb_aprobar, message_id=msg_id))
            assert cb_task is not None
            await asyncio.wait_for(edit_en_vuelo.wait(), timeout=5.0)
            cierre_task = asyncio.create_task(coord.cerrar())
            await asyncio.sleep(0.02)
            soltar_edit.set()
            await asyncio.wait_for(cierre_task, timeout=5.0)

            # Assert: nunca alcanzó decidir_y_emitir y limpió estado/executor
            assert llamadas_worker == []
            assert coord._executor is None
            assert coord._operacion_en_curso is False
        finally:
            soltar_edit.set()
            await coord.cerrar()


# ===========================================================================
# 11. CR-01 y CR-02 — Cierre acotado con workers activos y CancelledError
# ===========================================================================


class _SesionPruebaStub:
    """Sesion minima en memoria para comprobar invalidacion en tests de cierre."""

    def __init__(self, token: str = "tok-cr02", chat_id: int = 424242, message_id: int = 77) -> None:
        self.token = token
        self.chat_id = chat_id
        self.message_id = message_id
        self.descartada = False
        self.registro = self

    def descartar_todo(self) -> None:
        self.descartada = True


class TestCierreAcotadoWorkerCR01:
    """CR-01: shutdown acotado al deadline sin perder propiedad ni excepciones de workers."""

    @pytest.mark.asyncio
    async def test_cerrar_con_worker_normal_completa_y_libera_executor(self) -> None:
        loop = asyncio.get_running_loop()
        sender = _crear_sender_simulado()
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=424242,
            drain_timeout=2.0,
        )
        en_worker = asyncio.Event()
        terminado = asyncio.Event()
        soltar = threading.Event()

        def _trabajo() -> str:
            loop.call_soon_threadsafe(en_worker.set)
            try:
                assert soltar.wait(timeout=10.0)
                return "listo"
            finally:
                loop.call_soon_threadsafe(terminado.set)

        tarea_worker = (
            coord._lanzar_tarea(coord._correr_worker_para_test(_trabajo))
            if hasattr(coord, "_correr_worker_para_test")
            else asyncio.create_task(coord._ejecutar_en_worker(_trabajo))
        )
        try:
            await asyncio.wait_for(en_worker.wait(), timeout=5.0)
            cierre_task = asyncio.create_task(coord.cerrar())
            await asyncio.sleep(0)
            soltar.set()

            await asyncio.wait_for(cierre_task, timeout=5.0)
            resultado = await asyncio.wait_for(tarea_worker, timeout=5.0)
            assert resultado == "listo"
            assert coord.cerrado is True
            assert coord._executor is None
            assert coord.workers_activos == 0
            assert coord.workers_abandonados_en_cierre == 0
        finally:
            soltar.set()
            if not terminado.is_set():
                await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_cerrar_con_worker_que_falla_con_excepcion_termina_limpio_y_observa_error(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        import logging

        loop = asyncio.get_running_loop()
        sender = _crear_sender_simulado()
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=424242,
            drain_timeout=2.0,
        )
        en_worker = asyncio.Event()
        terminado = asyncio.Event()
        soltar = threading.Event()

        def _trabajo_fallido() -> None:
            loop.call_soon_threadsafe(en_worker.set)
            try:
                assert soltar.wait(timeout=10.0)
                raise RuntimeError("boom en worker durante cierre")
            finally:
                loop.call_soon_threadsafe(terminado.set)

        tarea_worker = asyncio.create_task(coord._ejecutar_en_worker(_trabajo_fallido))
        try:
            await asyncio.wait_for(en_worker.wait(), timeout=5.0)
            with caplog.at_level(logging.WARNING, logger="sky_claw"):
                cierre_task = asyncio.create_task(coord.cerrar())
                await asyncio.sleep(0)
                soltar.set()
                await asyncio.wait_for(cierre_task, timeout=5.0)

            with pytest.raises(RuntimeError, match="boom en worker durante cierre"):
                await asyncio.wait_for(tarea_worker, timeout=5.0)
            assert coord._executor is None
            assert coord.workers_activos == 0
        finally:
            soltar.set()
            if not terminado.is_set():
                await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await coord.cerrar()

    @pytest.mark.asyncio
    async def test_cerrar_con_worker_bloqueado_mas_alla_de_drain_timeout_es_acotado_y_conserva_propiedad(
        self,
    ) -> None:
        import time

        loop = asyncio.get_running_loop()
        sender = _crear_sender_simulado()
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=424242,
            drain_timeout=0.05,
        )
        en_worker = asyncio.Event()
        terminado = asyncio.Event()
        soltar = threading.Event()

        def _trabajo_bloqueado() -> str:
            loop.call_soon_threadsafe(en_worker.set)
            try:
                assert soltar.wait(timeout=10.0)
                return "tardio"
            finally:
                loop.call_soon_threadsafe(terminado.set)

        async def _op_simulada() -> None:
            await coord._ejecutar_en_worker(_trabajo_bloqueado)

        tarea = coord._lanzar_tarea(_op_simulada())
        try:
            await asyncio.wait_for(en_worker.wait(), timeout=5.0)

            inicio = time.monotonic()
            await asyncio.wait_for(coord.cerrar(), timeout=2.0)
            transcurrido = time.monotonic() - inicio

            assert transcurrido < 1.0
            assert coord.cerrado is True
            assert coord._executor is None
            # Propiedad supervisada conservada mientras el hilo sigue vivo
            assert coord.workers_activos == 1
            assert coord.workers_abandonados_en_cierre >= 1

            # Post-cierre no admite nuevas operaciones ni recrea executor
            with pytest.raises(RuntimeError):
                await coord._ejecutar_en_worker(lambda: "no debe correr")
            assert coord._executor is None

            # Al desbloquear luego el worker, termina sin colgar y libera la propiedad
            soltar.set()
            await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await asyncio.gather(tarea, return_exceptions=True)
            assert await coord.esperar_workers_abandonados(timeout=5.0)
            assert coord.workers_activos == 0
            assert coord._executor is None
        finally:
            soltar.set()
            if not terminado.is_set():
                await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await asyncio.gather(tarea, return_exceptions=True)
            await coord.esperar_workers_abandonados(timeout=5.0)
            await coord.esperar_workers_abandonados(timeout=5.0)

    @pytest.mark.asyncio
    async def test_worker_tardio_que_falla_tras_cerrar_no_pierde_excepcion_ni_deja_future_sin_recuperar(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        import gc
        import logging
        import sys

        loop = asyncio.get_running_loop()
        sender = _crear_sender_simulado()
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=424242,
            drain_timeout=0.05,
        )
        en_worker = asyncio.Event()
        terminado = asyncio.Event()
        soltar = threading.Event()
        unraisables: list[object] = []
        hook_previo = sys.unraisablehook

        def _capturar_unraisable(args: object) -> None:
            unraisables.append(args)

        sys.unraisablehook = _capturar_unraisable  # type: ignore[assignment]
        try:

            def _trabajo_tardio_con_error() -> None:
                loop.call_soon_threadsafe(en_worker.set)
                try:
                    assert soltar.wait(timeout=10.0)
                    raise RuntimeError("boom tardio pos-cierre")
                finally:
                    loop.call_soon_threadsafe(terminado.set)

            async def _op_simulada() -> None:
                await coord._ejecutar_en_worker(_trabajo_tardio_con_error)

            tarea = coord._lanzar_tarea(_op_simulada())
            await asyncio.wait_for(en_worker.wait(), timeout=5.0)

            await asyncio.wait_for(coord.cerrar(), timeout=2.0)
            assert coord.workers_activos == 1

            with caplog.at_level(logging.WARNING, logger="sky_claw"):
                soltar.set()
                await asyncio.wait_for(terminado.wait(), timeout=5.0)
                await asyncio.gather(tarea, return_exceptions=True)
                assert await coord.esperar_workers_abandonados(timeout=5.0)
                gc.collect()

            assert coord.workers_activos == 0
            assert any("boom tardio pos-cierre" in msg for msg in coord.errores_tardios_worker)
            assert any("boom tardio pos-cierre" in r.getMessage() for r in caplog.records)
            assert unraisables == []
        finally:
            sys.unraisablehook = hook_previo
            soltar.set()
            if not terminado.is_set():
                await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await coord.esperar_workers_abandonados(timeout=5.0)

    @pytest.mark.asyncio
    async def test_cierre_repetido_tras_abandono_es_idempotente_y_acotado(self) -> None:
        import time

        loop = asyncio.get_running_loop()
        sender = _crear_sender_simulado()
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=424242,
            drain_timeout=0.05,
        )
        en_worker = asyncio.Event()
        terminado = asyncio.Event()
        soltar = threading.Event()

        def _trabajo() -> None:
            loop.call_soon_threadsafe(en_worker.set)
            try:
                assert soltar.wait(timeout=10.0)
            finally:
                loop.call_soon_threadsafe(terminado.set)

        tarea = coord._lanzar_tarea(coord._ejecutar_en_worker(_trabajo))
        try:
            await asyncio.wait_for(en_worker.wait(), timeout=5.0)
            await asyncio.wait_for(coord.cerrar(), timeout=2.0)
            assert coord.workers_activos == 1

            t0 = time.monotonic()
            await asyncio.wait_for(coord.cerrar(), timeout=2.0)
            await asyncio.wait_for(coord.cerrar(), timeout=2.0)
            assert time.monotonic() - t0 < 0.5
            assert coord._executor is None
            assert coord.workers_activos == 1
        finally:
            soltar.set()
            if not terminado.is_set():
                await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await asyncio.gather(tarea, return_exceptions=True)
            await coord.esperar_workers_abandonados(timeout=5.0)

    @pytest.mark.asyncio
    async def test_cierre_concurrente_con_operacion_admitida_no_recrea_executor_ni_escapa_deadline(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import sky_claw.app.comms.golden_master_hitl as gm_mod

        rig = RigStockManual(tmp_path, steam_activo=True)
        coord, _wh, polling, _sender, _router = _construir_entorno(rig)
        coord._drain_timeout = 0.05

        llamadas_worker: list[str] = []

        def _diag_falso(_root: pathlib.Path) -> object:
            llamadas_worker.append("ejecutado")
            raise AssertionError("No debe correr worker tras cierre concurrente")

        monkeypatch.setattr(gm_mod, "diagnosticar_estado_durable", _diag_falso)

        admitido = asyncio.Event()
        habilitar_diagnostico = asyncio.Event()
        original_correr_diagnostico = coord._correr_diagnostico

        async def _barrera_pre_worker(*, chat_id: int) -> None:
            assert coord._operacion_en_curso is True
            admitido.set()
            await habilitar_diagnostico.wait()
            await original_correr_diagnostico(chat_id=chat_id)

        monkeypatch.setattr(coord, "_correr_diagnostico", _barrera_pre_worker)

        # Disparar comando /gm_estado soportado, confirmar admisión real y cerrar en paralelo antes del worker
        t_cmd = asyncio.create_task(polling._process_raw_update(_update_texto(901, "/gm_estado")))
        await asyncio.wait_for(admitido.wait(), timeout=5.0)
        t_c1 = asyncio.create_task(coord.cerrar())
        t_c2 = asyncio.create_task(coord.cerrar())
        await asyncio.sleep(0)
        assert coord.cerrado is True
        habilitar_diagnostico.set()
        await asyncio.wait_for(asyncio.gather(t_c1, t_c2), timeout=2.0)
        await asyncio.wait_for(t_cmd, timeout=5.0)

        assert llamadas_worker == []
        assert coord.cerrado is True
        assert coord._executor is None

    @pytest.mark.asyncio
    async def test_worker_ejecutando_operacion_durable_simulada_completa_sin_corrupcion_tras_timeout_cierre(
        self,
        tmp_path: pathlib.Path,
    ) -> None:
        from sky_claw.local.frozen_runtime.root_lock import participant_lock
        from sky_claw.local.frozen_runtime.storage import initialize_frozen_runtime_storage

        storage_root = tmp_path / "FrozenRuntime"
        assert initialize_frozen_runtime_storage(storage_root).success
        archivo_durable = storage_root / "estado_simulado.json"

        loop = asyncio.get_running_loop()
        sender = _crear_sender_simulado()
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=424242,
            drain_timeout=0.05,
        )
        dentro_lock = asyncio.Event()
        terminado = asyncio.Event()
        soltar = threading.Event()

        def _op_durable() -> None:
            with participant_lock(storage_root):
                loop.call_soon_threadsafe(dentro_lock.set)
                try:
                    assert soltar.wait(timeout=10.0)
                    archivo_durable.write_text('{"fase": "confirmado", "ok": true}\n', encoding="utf-8")
                finally:
                    loop.call_soon_threadsafe(terminado.set)

        tarea = coord._lanzar_tarea(coord._ejecutar_en_worker(_op_durable))
        try:
            await asyncio.wait_for(dentro_lock.wait(), timeout=5.0)
            await asyncio.wait_for(coord.cerrar(), timeout=2.0)
            assert coord.workers_activos == 1

            # Liberar: la operación durable debe concluir limpiamente dentro de su lock sin corromperse
            soltar.set()
            await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await asyncio.gather(tarea, return_exceptions=True)
            assert await coord.esperar_workers_abandonados(timeout=5.0)

            assert coord.workers_activos == 0
            assert '"fase": "confirmado"' in archivo_durable.read_text(encoding="utf-8")
            assert diagnosticar_estado_durable(storage_root).estado is EstadoDurable.LIMPIO
        finally:
            soltar.set()
            if not terminado.is_set():
                await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await asyncio.gather(tarea, return_exceptions=True)
            await coord.esperar_workers_abandonados(timeout=5.0)


class TestCancelacionCierreCR02:
    """CR-02: cancelar cerrar() ejecuta cleanup crítico y propaga CancelledError."""

    @pytest.mark.asyncio
    async def test_cancelar_cerrar_mientras_drena_worker_ejecuta_cleanup_critico_y_propaga_cancelled_error(
        self,
    ) -> None:
        loop = asyncio.get_running_loop()
        sender = _crear_sender_simulado()
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=424242,
            drain_timeout=10.0,
        )
        sesion_abierta = _SesionPruebaStub(token="tok-cr02-cancel")
        coord._sesion_activa = sesion_abierta  # type: ignore[assignment]

        en_worker = asyncio.Event()
        terminado = asyncio.Event()
        soltar = threading.Event()

        def _trabajo() -> None:
            loop.call_soon_threadsafe(en_worker.set)
            try:
                assert soltar.wait(timeout=10.0)
            finally:
                loop.call_soon_threadsafe(terminado.set)

        tarea = coord._lanzar_tarea(coord._ejecutar_en_worker(_trabajo))
        try:
            await asyncio.wait_for(en_worker.wait(), timeout=5.0)
            cierre_task = asyncio.create_task(coord.cerrar())
            await asyncio.sleep(0)
            assert not cierre_task.done()

            cierre_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(cierre_task, timeout=5.0)

            assert coord.cerrado is True
            assert coord._executor is None
            assert coord._sesion_activa is None
            assert sesion_abierta.descartada is True
            assert "tok-cr02-cancel" in coord._tokens_invalidados
            assert coord.workers_activos == 1
        finally:
            soltar.set()
            if not terminado.is_set():
                await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await asyncio.gather(tarea, return_exceptions=True)
            await coord.esperar_workers_abandonados(timeout=5.0)
            await asyncio.sleep(0)

    @pytest.mark.asyncio
    async def test_cancelar_cerrar_con_fallo_en_cleanup_observa_error_sin_ocultar_cancelacion(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        import logging

        class _SesionFallaCleanup(_SesionPruebaStub):
            def descartar_todo(self) -> None:
                raise RuntimeError("fallo critico de cleanup en descartar_todo")

        loop = asyncio.get_running_loop()
        sender = _crear_sender_simulado()
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=424242,
            drain_timeout=10.0,
        )
        coord._sesion_activa = _SesionFallaCleanup(token="tok-cr02-err")  # type: ignore[assignment]

        en_worker = asyncio.Event()
        terminado = asyncio.Event()
        soltar = threading.Event()

        def _trabajo() -> None:
            loop.call_soon_threadsafe(en_worker.set)
            try:
                assert soltar.wait(timeout=10.0)
            finally:
                loop.call_soon_threadsafe(terminado.set)

        tarea = coord._lanzar_tarea(coord._ejecutar_en_worker(_trabajo))
        try:
            await asyncio.wait_for(en_worker.wait(), timeout=5.0)
            with caplog.at_level(logging.WARNING, logger="sky_claw"):
                cierre_task = asyncio.create_task(coord.cerrar())
                await asyncio.sleep(0)
                cierre_task.cancel()

                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(cierre_task, timeout=5.0)

            assert coord.cerrado is True
            assert coord._executor is None
            assert coord._sesion_activa is None
            assert any("fallo critico de cleanup en descartar_todo" in msg for msg in coord.errores_cierre)
            assert any("fallo critico de cleanup en descartar_todo" in r.getMessage() for r in caplog.records)
        finally:
            soltar.set()
            if not terminado.is_set():
                await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await asyncio.gather(tarea, return_exceptions=True)
            await coord.esperar_workers_abandonados(timeout=5.0)
            await asyncio.sleep(0)


class TestAuditoriaCruzadaInteraccionesS8:
    """Auditoría cruzada §8: interacciones shutdown/cancelación/hot-reload/reutilización/orden."""

    @pytest.mark.asyncio
    async def test_shutdown_durante_preparacion_hitl_es_acotado_y_no_deja_sesion_abierta(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import time

        import sky_claw.app.comms.golden_master_hitl as gm_mod

        rig = RigStockManual(tmp_path, steam_activo=True)
        loop = asyncio.get_running_loop()
        en_preparar = asyncio.Event()
        terminado = asyncio.Event()
        soltar = threading.Event()
        sesion_orig = gm_mod.SesionTransicionGoldenMaster

        class _SesionPrepararBloqueado(sesion_orig):  # type: ignore[misc, valid-type]
            def preparar(self, *args: object, **kwargs: object) -> object:
                loop.call_soon_threadsafe(en_preparar.set)
                try:
                    assert soltar.wait(timeout=10.0)
                    return super().preparar(*args, **kwargs)  # type: ignore[arg-type]
                finally:
                    loop.call_soon_threadsafe(terminado.set)

        monkeypatch.setattr(gm_mod, "SesionTransicionGoldenMaster", _SesionPrepararBloqueado)
        coord, _wh, polling, sender, _router = _construir_entorno(rig)
        coord._drain_timeout = 0.05
        tarea_cmd: asyncio.Task[None] | None = None
        try:
            tarea_cmd = asyncio.create_task(polling._process_raw_update(_update_texto(910, "/gm_preparar")))
            await asyncio.wait_for(en_preparar.wait(), timeout=5.0)
            envios_antes_cierre = sender.send.await_count

            t0 = time.monotonic()
            await asyncio.wait_for(coord.cerrar(), timeout=5.0)
            assert time.monotonic() - t0 < 1.0
            assert coord.cerrado is True
            assert coord._executor is None
            assert coord.workers_activos == 1

            soltar.set()
            await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await asyncio.wait_for(tarea_cmd, timeout=5.0)
            assert await coord.esperar_workers_abandonados(timeout=5.0)
            assert coord.workers_activos == 0
            assert coord._sesion_activa is None
            assert sender.send.await_count == envios_antes_cierre
        finally:
            soltar.set()
            if tarea_cmd is not None and not tarea_cmd.done():
                await asyncio.gather(tarea_cmd, return_exceptions=True)
            await coord.esperar_workers_abandonados(timeout=5.0)

    @SOLO_WINDOWS
    @pytest.mark.asyncio
    async def test_shutdown_durante_decision_de_aprobacion_mantiene_acotado_e_integridad(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
        exclusion_de_test: str,
    ) -> None:
        import time

        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        loop = asyncio.get_running_loop()
        en_decision = asyncio.Event()
        terminado = asyncio.Event()
        soltar = threading.Event()
        orig_actualizar = binder_module.actualizar_game_path_por_handle

        def _actualizar_bloqueado(*args: object, **kwargs: object) -> object:
            loop.call_soon_threadsafe(en_decision.set)
            try:
                assert soltar.wait(timeout=10.0)
                return orig_actualizar(*args, **kwargs)  # type: ignore[arg-type]
            finally:
                loop.call_soon_threadsafe(terminado.set)

        monkeypatch.setattr(binder_module, "actualizar_game_path_por_handle", _actualizar_bloqueado)
        coord, _wh, polling, sender, _router = _construir_entorno(rig)
        coord._drain_timeout = 0.05
        tarea_cb: asyncio.Task[None] | None = None
        try:
            await polling._process_raw_update(_update_texto(920, "/gm_preparar"))
            await coord.esperar_idle()
            cb_data, msg_id, _ = _extraer_token_de_ultimo_envio(sender, "approve")

            tarea_cb = asyncio.create_task(
                polling._process_raw_update(_update_callback(921, cb_data, message_id=msg_id))
            )
            await asyncio.wait_for(en_decision.wait(), timeout=5.0)
            envios_antes_cierre = sender.send.await_count

            t0 = time.monotonic()
            await asyncio.wait_for(coord.cerrar(), timeout=5.0)
            assert time.monotonic() - t0 < 1.0
            assert coord.cerrado is True
            assert coord._executor is None
            assert coord.workers_activos == 1

            soltar.set()
            await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await asyncio.wait_for(tarea_cb, timeout=5.0)
            assert await coord.esperar_workers_abandonados(timeout=5.0)
            assert coord.workers_activos == 0
            assert coord.errores_tardios_worker == ()
            assert sender.send.await_count == envios_antes_cierre
            assert diagnosticar_estado_durable(rig.storage).estado is EstadoDurable.LIMPIO
            evidencia_ini = leer_game_path_de_mo2(rig.mo2_active_global / "modorganizer.ini")
            assert evidencia_ini.state is ObservationState.OBSERVED
            assert pathlib.Path(evidencia_ini.path or "").resolve() == rig.clone_root.resolve()
            assert exclusion_de_test in {"real", "doble_posix"}
        finally:
            soltar.set()
            if tarea_cb is not None and not tarea_cb.done():
                await asyncio.gather(tarea_cb, return_exceptions=True)
            await coord.esperar_workers_abandonados(timeout=5.0)

    @pytest.mark.asyncio
    async def test_shutdown_durante_abandono_autorizado_mantiene_acotado_y_suprime_mensajes_tardios(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import time

        import sky_claw.app.comms.golden_master_hitl as gm_mod

        rig = RigStockManual(tmp_path, steam_activo=True)
        tx_id = _simular_crash_pre_pending(rig, monkeypatch)
        loop = asyncio.get_running_loop()
        en_abandono = asyncio.Event()
        terminado = asyncio.Event()
        soltar = threading.Event()
        orig_abandonar = gm_mod.abandonar_transicion_consumida

        def _abandonar_bloqueado(*args: object, **kwargs: object) -> object:
            loop.call_soon_threadsafe(en_abandono.set)
            try:
                assert soltar.wait(timeout=10.0)
                return orig_abandonar(*args, **kwargs)  # type: ignore[arg-type]
            finally:
                loop.call_soon_threadsafe(terminado.set)

        monkeypatch.setattr(gm_mod, "abandonar_transicion_consumida", _abandonar_bloqueado)
        coord, _wh, polling, sender, _router = _construir_entorno(rig)
        coord._drain_timeout = 0.05
        tarea_abandono: asyncio.Task[None] | None = None
        try:
            tarea_abandono = asyncio.create_task(
                polling._process_raw_update(_update_texto(930, f"/gm_abandonar {tx_id} cierre concurrente"))
            )
            await asyncio.wait_for(en_abandono.wait(), timeout=5.0)
            envios_antes_cierre = sender.send.await_count

            t0 = time.monotonic()
            await asyncio.wait_for(coord.cerrar(), timeout=5.0)
            assert time.monotonic() - t0 < 1.0
            assert coord.cerrado is True
            assert coord._executor is None
            assert coord.workers_activos == 1

            soltar.set()
            await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await asyncio.wait_for(tarea_abandono, timeout=5.0)
            assert await coord.esperar_workers_abandonados(timeout=5.0)
            assert coord.workers_activos == 0
            assert coord.errores_tardios_worker == ()
            assert sender.send.await_count == envios_antes_cierre
            assert diagnosticar_estado_durable(rig.storage).estado is EstadoDurable.LIMPIO
        finally:
            soltar.set()
            if tarea_abandono is not None and not tarea_abandono.done():
                await asyncio.gather(tarea_abandono, return_exceptions=True)
            await coord.esperar_workers_abandonados(timeout=5.0)

    @pytest.mark.asyncio
    async def test_reutilizacion_coordinador_abierto_y_reemplazo_tras_cierre(
        self,
        tmp_path: pathlib.Path,
    ) -> None:
        rig = RigStockManual(tmp_path, steam_activo=True)
        sender1 = _crear_sender_simulado()
        sender2 = _crear_sender_simulado()
        objetivo = _objetivo_desde_rig(rig)
        ctx = SimpleNamespace(
            golden_master_coordinator=None,
            _golden_master_objetivo=objetivo,
            _stopping=False,
        )

        coord1 = await asegurar_coordinador_golden_master(ctx, sender=sender1, authorized_user_id=OPERADOR)
        polling = TelegramPolling(
            token="123:ABC",
            webhook_handler=TelegramWebhook(
                router=MagicMock(chat=AsyncMock(return_value="ok")),
                sender=sender1,
                session=MagicMock(spec=aiohttp.ClientSession),
                authorized_user_id=OPERADOR,
                hitl_registry=TelegramHITLMessageRegistry(),
                golden_master_coordinator=coord1,
            ),
            gateway=MagicMock(),
            session=MagicMock(spec=aiohttp.ClientSession),
            interval=0,
            authorized_chat_id=OPERADOR,
        )
        # Reutilización normal en múltiples ciclos y hot-reload
        await polling._process_raw_update(_update_texto(940, "/gm_preparar"))
        await coord1.esperar_idle()
        _, msg_id, _ = _extraer_token_de_ultimo_envio(sender1, "approve")
        cb_deny, _, _ = _extraer_token_de_ultimo_envio(sender1, "deny")
        await polling._process_raw_update(_update_callback(941, cb_deny, message_id=msg_id))
        await coord1.esperar_idle()

        coord1_reused = await asegurar_coordinador_golden_master(ctx, sender=sender2, authorized_user_id=OPERADOR)
        assert coord1_reused is coord1
        assert not coord1.cerrado

        # Tras cerrar coord1, un contexto activo obtiene un nuevo coordinador en lugar de un zombi cerrado
        await coord1.cerrar()
        assert coord1.cerrado is True
        coord2 = await asegurar_coordinador_golden_master(ctx, sender=sender2, authorized_user_id=OPERADOR)
        try:
            assert coord2 is not coord1
            assert not coord2.cerrado
            assert ctx.golden_master_coordinator is coord2
            # La referencia antigua cerrada permanece cerrada
            assert coord1.cerrado is True
            # Si ctx está en shutdown, no crea un tercer coordinador tras cerrar coord2
            await coord2.cerrar()
            ctx._stopping = True
            coord3 = await asegurar_coordinador_golden_master(ctx, sender=sender2, authorized_user_id=OPERADOR)
            assert coord3 is coord2
            assert coord3.cerrado is True
        finally:
            await coord2.cerrar()

    @pytest.mark.asyncio
    async def test_rechazo_comandos_y_callbacks_despues_del_cierre_y_single_flight_preservado(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import sky_claw.app.comms.golden_master_hitl as gm_mod

        rig = RigStockManual(tmp_path, steam_activo=True)
        loop = asyncio.get_running_loop()
        en_worker = asyncio.Event()
        terminado = asyncio.Event()
        soltar = threading.Event()
        sesion_orig = gm_mod.SesionTransicionGoldenMaster

        class _SesionLenta(sesion_orig):  # type: ignore[misc, valid-type]
            def preparar(self, *args: object, **kwargs: object) -> object:
                loop.call_soon_threadsafe(en_worker.set)
                try:
                    assert soltar.wait(timeout=10.0)
                    return super().preparar(*args, **kwargs)  # type: ignore[arg-type]
                finally:
                    loop.call_soon_threadsafe(terminado.set)

        monkeypatch.setattr(gm_mod, "SesionTransicionGoldenMaster", _SesionLenta)
        coord, _wh, polling, sender, router = _construir_entorno(rig)
        t_prep = asyncio.create_task(polling._process_raw_update(_update_texto(950, "/gm_preparar")))
        try:
            await asyncio.wait_for(en_worker.wait(), timeout=5.0)
            # Single-flight rechaza operación concurrente mientras /gm_preparar sigue vivo
            await polling._process_raw_update(_update_texto(951, "/gm_estado"))
            assert "operación golden master en curso" in sender.send.await_args_list[-1].args[1].casefold()
            soltar.set()
            await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await asyncio.wait_for(t_prep, timeout=5.0)
            await coord.esperar_idle()
        finally:
            soltar.set()
            if not t_prep.done():
                await asyncio.gather(t_prep, return_exceptions=True)

        cb_data, msg_id, _ = _extraer_token_de_ultimo_envio(sender, "approve")
        await coord.cerrar()
        assert coord.cerrado is True
        assert coord._executor is None

        # Todo comando o callback recibido tras cerrar se rechaza cerrado y nunca recrea executor ni cae al LLM
        for uid, texto in enumerate(
            [
                "/gm_estado",
                "/gm_preparar",
                "/gm_aprobar falso",
                "/gm_reanudar tx-falso",
                "/gm_abandonar tx-falso motivo",
            ],
            start=960,
        ):
            await polling._process_raw_update(_update_texto(uid, texto))
            assert "cerrado" in sender.send.await_args_list[-1].args[1].casefold()

        await polling._process_raw_update(_update_callback(969, cb_data, message_id=msg_id))
        assert "cerrado" in str(sender.answer_callback_query.await_args_list[-1]).casefold()
        assert coord._executor is None
        router.chat.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cierre_polling_antes_de_destruir_sesion_http_en_app_context_y_telegram_mode(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import argparse
        from unittest.mock import patch

        from sky_claw.app.modes import telegram_mode
        from sky_claw.app_context import AppContext

        # Parte A: AppContext.stop() detiene polling ANTES de cerrar coordinador y ANTES de destruir network.session
        args = argparse.Namespace(
            db_path=str(tmp_path / "app.db"),
            mo2_root=tmp_path / "MO2",
            staging_dir=tmp_path / "staging",
            provider="ollama",
            operator_chat_id=OPERADOR,
            loot_exe=None,
            install_dir=None,
            mode="cli",
        )
        ctx = AppContext(args)
        eventos: list[str] = []
        session_fake = MagicMock()
        session_fake.closed = False

        async def _network_close() -> None:
            eventos.append("network.close")
            session_fake.closed = True

        coord = CoordinadorTelegramGoldenMaster(sender=_crear_sender_simulado(), operador_autorizado=OPERADOR)
        orig_cerrar = coord.cerrar

        async def _coord_cerrar() -> None:
            assert not session_fake.closed
            eventos.append("coord.cerrar")
            await orig_cerrar()

        coord.cerrar = _coord_cerrar  # type: ignore[method-assign]

        polling_fake = MagicMock()

        async def _polling_stop() -> None:
            assert not session_fake.closed
            eventos.append("polling.stop")

        polling_fake.stop = AsyncMock(side_effect=_polling_stop)

        ctx._push_startup_cleanup(_network_close)
        ctx.golden_master_coordinator = coord
        ctx.polling = polling_fake

        await ctx.stop()
        assert eventos == ["polling.stop", "coord.cerrar", "network.close"]
        assert session_fake.closed is True

        # Parte B: telegram_mode._run_telegram detiene polling antes de cerrar coordinador y con session abierta
        eventos_modo: list[str] = []
        session_modo = MagicMock()
        session_modo.closed = False
        coord_modo = CoordinadorTelegramGoldenMaster(sender=_crear_sender_simulado(), operador_autorizado=OPERADOR)
        orig_cerrar_modo = coord_modo.cerrar

        async def _cerrar_modo() -> None:
            assert not session_modo.closed
            eventos_modo.append("coord.cerrar")
            await orig_cerrar_modo()

        coord_modo.cerrar = _cerrar_modo  # type: ignore[method-assign]

        async def _asegurar_modo(*_a: object, **_kw: object) -> CoordinadorTelegramGoldenMaster:
            return coord_modo

        iniciado = asyncio.Event()

        def _polling_modo(**_kw: object) -> MagicMock:
            poll = MagicMock()

            async def _start() -> None:
                iniciado.set()

            async def _stop() -> None:
                assert not session_modo.closed
                eventos_modo.append("polling.stop")

            poll.start = AsyncMock(side_effect=_start)
            poll.stop = AsyncMock(side_effect=_stop)
            return poll

        ctx_modo = MagicMock()
        ctx_modo.local_config = SimpleNamespace(telegram_bot_token="123:ABC", telegram_chat_id=str(OPERADOR))
        ctx_modo.operator_chat_id = OPERADOR
        ctx_modo._operator_chat_id_resuelto = True
        ctx_modo._args = SimpleNamespace(operator_chat_id=OPERADOR)
        ctx_modo.router = MagicMock()
        ctx_modo.sender = _crear_sender_simulado()
        ctx_modo.network = SimpleNamespace(session=session_modo, gateway=MagicMock())
        ctx_modo.hitl = None
        ctx_modo.telegram_hitl_registry = None

        with (
            patch.object(telegram_mode, "asegurar_coordinador_golden_master", side_effect=_asegurar_modo),
            patch.object(telegram_mode, "TelegramWebhook", return_value=MagicMock()),
            patch.object(telegram_mode, "TelegramPolling", side_effect=_polling_modo),
        ):
            tarea_modo = asyncio.create_task(telegram_mode._run_telegram(ctx_modo, "127.0.0.1", 0))
            await asyncio.wait_for(iniciado.wait(), timeout=5.0)
            tarea_modo.cancel()
            await asyncio.wait_for(tarea_modo, timeout=5.0)

        assert eventos_modo == ["polling.stop", "coord.cerrar"]

    @pytest.mark.asyncio
    async def test_cancelacion_de_cerrar_con_entrega_en_vuelo_solicita_cancelacion_entrega_y_propaga(
        self,
    ) -> None:
        from sky_claw.app.comms.golden_master_hitl import _EntregaEnVuelo

        loop = asyncio.get_running_loop()
        sender = _crear_sender_simulado()
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=OPERADOR,
            drain_timeout=10.0,
        )
        en_worker = asyncio.Event()
        terminado = asyncio.Event()
        soltar = threading.Event()

        def _trabajo() -> None:
            loop.call_soon_threadsafe(en_worker.set)
            try:
                assert soltar.wait(timeout=10.0)
            finally:
                loop.call_soon_threadsafe(terminado.set)

        entrega_viva = _EntregaEnVuelo(sender=sender, chat_id=OPERADOR, token="tok-entrega-cancel")
        entrega_viva.iniciada.set()
        entrega_tarea = asyncio.create_task(asyncio.sleep(10.0))
        entrega_viva.tarea = entrega_tarea
        with coord._entregas_lock:
            coord._entregas_en_vuelo.add(entrega_viva)

        tarea = coord._lanzar_tarea(coord._ejecutar_en_worker(_trabajo))
        try:
            await asyncio.wait_for(en_worker.wait(), timeout=5.0)
            cierre_task = asyncio.create_task(coord.cerrar())
            await asyncio.sleep(0)
            cierre_task.cancel()

            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(cierre_task, timeout=5.0)

            assert entrega_viva.abortada.is_set()
            assert entrega_viva.cancelacion_pedida is True
            assert coord.cerrado is True
        finally:
            soltar.set()
            if not terminado.is_set():
                await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await asyncio.gather(tarea, entrega_tarea, return_exceptions=True)
            with coord._entregas_lock:
                coord._entregas_en_vuelo.clear()
            await coord.esperar_workers_abandonados(timeout=5.0)
            await asyncio.sleep(0)


class TestCicloVidaWorkersAbandonados:
    """Verifica que workers abandonados o encolados al cerrar no muten estado ni toquen transporte liberado."""

    @SOLO_WINDOWS
    @pytest.mark.asyncio
    async def test_worker_abandonado_en_decision_no_entra_a_ejecutar_binder_tras_cerrar(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
        exclusion_de_test: str,
    ) -> None:
        import time

        import sky_claw.app.comms.golden_master_hitl as gm_mod

        rig = RigStockManual(tmp_path, steam_activo=True)
        monkeypatch.setattr(approval_module, "EMISION_PRODUCTIVA_HABILITADA", True)
        loop = asyncio.get_running_loop()
        en_decidir = asyncio.Event()
        terminado = asyncio.Event()
        soltar = threading.Event()
        ejecutar_invocado = False
        sesion_orig = gm_mod.SesionTransicionGoldenMaster

        class _SesionLentaEnDecision(sesion_orig):  # type: ignore[misc, valid-type]
            def decidir_y_emitir(self, *args: object, **kwargs: object) -> object:
                res = super().decidir_y_emitir(*args, **kwargs)  # type: ignore[arg-type]
                loop.call_soon_threadsafe(en_decidir.set)
                try:
                    assert soltar.wait(timeout=10.0)
                finally:
                    loop.call_soon_threadsafe(terminado.set)
                return res

            def ejecutar(self, *args: object, **kwargs: object) -> object:
                nonlocal ejecutar_invocado
                ejecutar_invocado = True
                return super().ejecutar(*args, **kwargs)  # type: ignore[arg-type]

        def _binder_prohibido(**_kwargs: object) -> object:
            raise AssertionError("No debe invocar el binder después de cerrar el coordinador")

        monkeypatch.setattr(gm_mod, "SesionTransicionGoldenMaster", _SesionLentaEnDecision)
        monkeypatch.setattr(binder_module, "ejecutar_transicion_binder", _binder_prohibido)

        coord, _wh, polling, sender, _router = _construir_entorno(rig)
        coord._drain_timeout = 0.05
        tarea_cb: asyncio.Task[None] | None = None
        try:
            await polling._process_raw_update(_update_texto(950, "/gm_preparar"))
            await coord.esperar_idle()
            cb_data, msg_id, _ = _extraer_token_de_ultimo_envio(sender, "approve")

            tarea_cb = asyncio.create_task(
                polling._process_raw_update(_update_callback(951, cb_data, message_id=msg_id))
            )
            await asyncio.wait_for(en_decidir.wait(), timeout=5.0)
            envios_al_cerrar = sender.send.await_count
            ediciones_al_cerrar = sender.edit_message.await_count

            t0 = time.monotonic()
            await asyncio.wait_for(coord.cerrar(), timeout=5.0)
            assert time.monotonic() - t0 < 1.0
            assert coord.cerrado is True
            assert coord.workers_activos == 1

            # Simular liberación de recursos críticos (sesión HTTP cerrada) tras cerrar().
            sender.send.side_effect = RuntimeError("Session is closed")
            sender.edit_message.side_effect = RuntimeError("Session is closed")

            soltar.set()
            await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await asyncio.wait_for(tarea_cb, timeout=5.0)
            assert await coord.esperar_workers_abandonados(timeout=5.0)
            assert ejecutar_invocado is False
            assert coord.workers_activos == 0
            assert coord._workers_abandonados_ids == set()
            assert coord.errores_tardios_worker == ()
            assert sender.send.await_count == envios_al_cerrar
            assert sender.edit_message.await_count == ediciones_al_cerrar
            evidencia_ini = leer_game_path_de_mo2(rig.mo2_active_global / "modorganizer.ini")
            assert evidencia_ini.state is ObservationState.OBSERVED
            assert pathlib.Path(evidencia_ini.path or "").resolve() == rig.manual_runtime.resolve()
            cfg_data = tomllib.loads(rig.config_path.read_text(encoding="utf-8"))
            assert pathlib.Path(cfg_data["skyrim_path"]).resolve() == rig.manual_runtime.resolve()
            assert diagnosticar_estado_durable(rig.storage).estado is EstadoDurable.LIMPIO
            assert exclusion_de_test in {"real", "doble_posix"}
        finally:
            soltar.set()
            if tarea_cb is not None and not tarea_cb.done():
                await asyncio.gather(tarea_cb, return_exceptions=True)
            await coord.esperar_workers_abandonados(timeout=5.0)

    @SOLO_WINDOWS
    @pytest.mark.asyncio
    async def test_worker_encolado_reanudar_y_abandonar_no_muta_estado_si_cerrar_ocurrio_antes_de_entrar(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
        exclusion_de_test: str,
    ) -> None:
        import sky_claw.app.comms.golden_master_hitl as gm_mod

        rig = RigStockManual(tmp_path, steam_activo=True)
        tx_id = _simular_crash_pre_pending(rig, monkeypatch)

        # Caso A: /gm_reanudar ya desencolado en el ThreadPoolExecutor justo cuando cerrar() toma efecto.
        reanudar_llamado = False
        abandonar_llamado = False
        sesion_orig = gm_mod.SesionTransicionGoldenMaster

        class _SesionVigilaReanudar(sesion_orig):  # type: ignore[misc, valid-type]
            def reanudar(self, *args: object, **kwargs: object) -> object:
                nonlocal reanudar_llamado
                reanudar_llamado = True
                return super().reanudar(*args, **kwargs)  # type: ignore[arg-type]

        def _abandonar_prohibido(*_args: object, **_kwargs: object) -> object:
            nonlocal abandonar_llamado
            abandonar_llamado = True
            raise AssertionError("abandonar_transicion_consumida no debe ejecutarse tras cerrar()")

        monkeypatch.setattr(gm_mod, "SesionTransicionGoldenMaster", _SesionVigilaReanudar)
        monkeypatch.setattr(gm_mod, "abandonar_transicion_consumida", _abandonar_prohibido)

        for comando in (f"/gm_reanudar {tx_id}", f"/gm_abandonar {tx_id} motivo cierre"):
            coord, _wh, polling, _sender, _router = _construir_entorno(rig)
            coord._drain_timeout = 0.05
            executor = coord._asegurar_executor()
            orig_submit = executor.submit
            worker_despertado = threading.Event()
            puede_entrar = threading.Event()

            def _submit_con_carrera(
                fn: object,
                *args: object,
                desp: threading.Event = worker_despertado,
                pe: threading.Event = puede_entrar,
                sub: object = orig_submit,
                **kwargs: object,
            ) -> object:
                def _envuelto() -> object:
                    desp.set()
                    assert pe.wait(timeout=10.0)
                    assert callable(fn)
                    return fn(*args, **kwargs)

                assert callable(sub)
                return sub(_envuelto)

            monkeypatch.setattr(executor, "submit", _submit_con_carrera)
            tarea_op: asyncio.Task[None] | None = None
            try:
                tarea_op = asyncio.create_task(polling._process_raw_update(_update_texto(952, comando)))
                assert await asyncio.to_thread(worker_despertado.wait, 5.0)
                await asyncio.wait_for(coord.cerrar(), timeout=5.0)
                puede_entrar.set()
                await asyncio.wait_for(tarea_op, timeout=5.0)
                await asyncio.sleep(0)
                assert await coord.esperar_workers_abandonados(timeout=5.0)
                assert coord.workers_activos == 0
                assert coord._workers_abandonados_ids == set()
                assert coord.errores_tardios_worker == ()
            finally:
                puede_entrar.set()
                if tarea_op is not None and not tarea_op.done():
                    await asyncio.gather(tarea_op, return_exceptions=True)
                await coord.esperar_workers_abandonados(timeout=5.0)

        assert reanudar_llamado is False
        assert abandonar_llamado is False
        assert diagnosticar_estado_durable(rig.storage).estado is EstadoDurable.REANUDABLE
        assert exclusion_de_test in {"real", "doble_posix"}

    @pytest.mark.asyncio
    async def test_workers_desencolados_en_cierre_abortan_antes_de_mutar_portables(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import sky_claw.app.comms.golden_master_hitl as gm_mod

        sender = _crear_sender_simulado()
        objetivo = ObjetivoTransicionGoldenMaster(
            storage_root=tmp_path / "storage",
            mo2_instance_dir=tmp_path / "mo2",
            clone_id="clone-1",
            managed_source_root=tmp_path / "managed",
        )
        llamadas: list[str] = []

        class _SesionProhibida:
            def __init__(self, **_kwargs: object) -> None:
                pass

            def preparar(self, **_kwargs: object) -> object:
                llamadas.append("preparar")
                raise AssertionError("preparar no debe correr tras cerrar()")

            def decidir_y_emitir(self, **_kwargs: object) -> object:
                llamadas.append("decidir")
                raise AssertionError("decidir_y_emitir no debe correr tras cerrar()")

            def ejecutar(self, **_kwargs: object) -> object:
                llamadas.append("ejecutar")
                raise AssertionError("ejecutar no debe correr tras cerrar()")

            def reanudar(self, **_kwargs: object) -> object:
                llamadas.append("reanudar")
                raise AssertionError("reanudar no debe correr tras cerrar()")

        monkeypatch.setattr(gm_mod, "SesionTransicionGoldenMaster", _SesionProhibida)
        monkeypatch.setattr(
            gm_mod,
            "diagnosticar_estado_durable",
            lambda *_a, **_kw: llamadas.append("diagnosticar"),  # type: ignore[arg-type]
        )
        monkeypatch.setattr(
            gm_mod,
            "abandonar_transicion_consumida",
            lambda *_a, **_kw: llamadas.append("abandonar"),  # type: ignore[arg-type]
        )

        for op in ("diag", "prep", "decision", "reanudar", "abandonar"):
            coord = CoordinadorTelegramGoldenMaster(
                sender=sender,
                operador_autorizado=OPERADOR,
                objetivo=objetivo,
                drain_timeout=0.05,
            )
            executor = coord._asegurar_executor()
            orig_submit = executor.submit
            despertado = threading.Event()
            soltar = threading.Event()

            def _submit_carrera(
                fn: object,
                *args: object,
                desp: threading.Event = despertado,
                evt_soltar: threading.Event = soltar,
                sub: object = orig_submit,
                **kwargs: object,
            ) -> object:
                def _envuelto() -> object:
                    desp.set()
                    assert evt_soltar.wait(timeout=10.0)
                    assert callable(fn)
                    return fn(*args, **kwargs)

                assert callable(sub)
                return sub(_envuelto)

            monkeypatch.setattr(executor, "submit", _submit_carrera)
            coord._operacion_en_curso = True
            identidad = verificar_identidad_telegram(
                {"from": {"id": OPERADOR}, "chat": {"id": OPERADOR, "type": "private"}},
                operador_configurado=OPERADOR,
            )
            if op == "diag":
                coro = coord._correr_diagnostico(chat_id=OPERADOR)
            elif op == "prep":
                coro = coord._correr_preparar(chat_id=OPERADOR, identidad=identidad)
            elif op == "decision":
                sesion_stub = _SesionPruebaStub(token="tok-pre")
                sesion_stub.sesion = _SesionProhibida()  # type: ignore[attr-defined]
                sesion_stub.solicitud = SimpleNamespace(  # type: ignore[attr-defined]
                    presentacion=SimpleNamespace(solicitud_id="sol-pre")
                )
                coord._sesion_activa = sesion_stub  # type: ignore[assignment]
                coro = coord._correr_decision_y_ejecucion(
                    sesion_activa=sesion_stub,  # type: ignore[arg-type]
                    decision=DecisionConsentimiento.APROBAR,
                    identidad=identidad,
                )
            elif op == "reanudar":
                coro = coord._correr_reanudar(chat_id=OPERADOR, transition_id="tx-1")
            else:
                coro = coord._correr_abandonar(
                    chat_id=OPERADOR, transition_id="tx-1", motivo="cierre", identidad=identidad
                )
            tarea = coord._lanzar_tarea(coro)
            try:
                assert await asyncio.to_thread(despertado.wait, 5.0)
                await asyncio.wait_for(coord.cerrar(), timeout=5.0)
                soltar.set()
                await asyncio.wait_for(asyncio.gather(tarea, return_exceptions=True), timeout=5.0)
                assert await coord.esperar_workers_abandonados(timeout=5.0)
                assert coord.workers_activos == 0
                assert coord._workers_abandonados_ids == set()
                assert coord.errores_tardios_worker == ()
            finally:
                soltar.set()
                if not tarea.done():
                    await asyncio.gather(tarea, return_exceptions=True)
                await coord.esperar_workers_abandonados(timeout=5.0)

        assert llamadas == []

    @pytest.mark.asyncio
    async def test_worker_preparar_error_tardio_tras_abandono_no_toca_transporte_y_limpia_abandonados_ids(
        self,
        tmp_path: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import sky_claw.app.comms.golden_master_hitl as gm_mod

        sender = _crear_sender_simulado()
        coord = CoordinadorTelegramGoldenMaster(
            sender=sender,
            operador_autorizado=OPERADOR,
            objetivo=ObjetivoTransicionGoldenMaster(
                storage_root=tmp_path / "storage",
                mo2_instance_dir=tmp_path / "mo2",
                clone_id="clone-1",
                managed_source_root=tmp_path / "managed",
            ),
            drain_timeout=0.05,
        )
        en_fallo = asyncio.Event()
        terminado = asyncio.Event()
        soltar = threading.Event()
        loop = asyncio.get_running_loop()

        class _SesionEntregaLuegoFalla:
            def __init__(self, **_kwargs: object) -> None:
                pass

            def preparar(self, *, identidad: object, entregar: object) -> object:
                _ = identidad
                assert callable(entregar)
                entregar(
                    _presentacion_prueba(
                        solicitud_id="sol-late-err",
                        approval_seq=1,
                        digest="dig-1",
                    )
                )
                loop.call_soon_threadsafe(en_fallo.set)
                try:
                    assert soltar.wait(timeout=10.0)
                    raise gm_mod.FrozenRuntimeError("fallo tardío tras entregar")
                finally:
                    loop.call_soon_threadsafe(terminado.set)

        monkeypatch.setattr(gm_mod, "SesionTransicionGoldenMaster", _SesionEntregaLuegoFalla)
        identidad = verificar_identidad_telegram(
            {"from": {"id": OPERADOR}, "chat": {"id": OPERADOR, "type": "private"}},
            operador_configurado=OPERADOR,
        )
        coord._operacion_en_curso = True
        tarea = coord._lanzar_tarea(coord._correr_preparar(chat_id=OPERADOR, identidad=identidad))
        try:
            await asyncio.wait_for(en_fallo.wait(), timeout=5.0)
            await asyncio.wait_for(coord.cerrar(), timeout=5.0)
            assert coord._cierre_abandonado is True
            assert coord.workers_abandonados_en_cierre == 1
            ediciones_en_cierre = sender.edit_message.await_count
            envios_en_cierre = sender.send.await_count
            # Sesión HTTP liberada: ninguna corutina post-abandono debe intentar editar ni enviar.
            sender.edit_message.side_effect = RuntimeError("Session is closed")
            sender.send.side_effect = RuntimeError("Session is closed")

            soltar.set()
            await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await asyncio.wait_for(asyncio.gather(tarea, return_exceptions=True), timeout=5.0)
            assert await coord.esperar_workers_abandonados(timeout=5.0)
            assert coord.workers_activos == 0
            assert coord._workers_abandonados_ids == set()
            assert coord.workers_abandonados_en_cierre == 1
            assert any("fallo tardío tras entregar" in err for err in coord.errores_tardios_worker)
            assert sender.edit_message.await_count == ediciones_en_cierre
            assert sender.send.await_count == envios_en_cierre
        finally:
            soltar.set()
            if not tarea.done():
                await asyncio.gather(tarea, return_exceptions=True)
            await coord.esperar_workers_abandonados(timeout=5.0)

    @pytest.mark.asyncio
    async def test_esperar_workers_abandonados_timeout_preserva_executors_y_reintenta_sin_perder_ownership(
        self,
    ) -> None:
        sender = _crear_sender_simulado()
        coord = CoordinadorTelegramGoldenMaster(sender=sender, operador_autorizado=OPERADOR, drain_timeout=0.05)
        shutting_down = threading.Event()
        release_shutdown = threading.Event()
        calls: list[bool] = []

        class _ExecutorLento:
            def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
                _ = cancel_futures
                calls.append(wait)
                shutting_down.set()
                assert release_shutdown.wait(timeout=10.0)

        coord._executors_abandonados.append(_ExecutorLento())  # type: ignore[arg-type]
        try:
            ok_1 = await coord.esperar_workers_abandonados(timeout=0.02)
            assert ok_1 is False
            assert len(coord._executors_abandonados) == 1
            assert shutting_down.is_set()

            release_shutdown.set()
            ok_2 = await coord.esperar_workers_abandonados(timeout=5.0)
            assert ok_2 is True
            assert coord._executors_abandonados == []
            assert calls == [True, True]
        finally:
            release_shutdown.set()

    def test_worker_bloqueado_en_io_no_cuelga_salida_del_interprete_tras_cerrar(self) -> None:
        """CodeRabbit PRRT_kwDOR1JjU863igUe: el worker daemonizado no bloquea `_python_exit` si un I/O queda colgado."""
        import subprocess
        import sys
        import textwrap

        repo_root = pathlib.Path(__file__).resolve().parents[1]
        script = textwrap.dedent(
            """
            import asyncio
            import threading
            from unittest.mock import AsyncMock, MagicMock
            from sky_claw.app.comms.golden_master_hitl import CoordinadorTelegramGoldenMaster

            async def _main() -> None:
                loop = asyncio.get_running_loop()
                sender = MagicMock()
                sender.send = AsyncMock()
                sender.edit_message = AsyncMock()
                sender.answer_callback = AsyncMock()
                coord = CoordinadorTelegramGoldenMaster(
                    sender=sender,
                    operador_autorizado=123456,
                    drain_timeout=0.05,
                )
                en_worker = asyncio.Event()
                nunca_termina = threading.Event()

                def _io_colgado() -> None:
                    loop.call_soon_threadsafe(en_worker.set)
                    nunca_termina.wait(timeout=60.0)

                coord._lanzar_tarea(coord._ejecutar_en_worker(_io_colgado))
                await asyncio.wait_for(en_worker.wait(), timeout=5.0)
                await asyncio.wait_for(coord.cerrar(), timeout=2.0)

            asyncio.run(_main())
            print("SALIDA_LIMPIA_TRAS_CERRAR")
            """
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=4.0,
            check=False,
        )
        assert proc.returncode == 0
        assert "SALIDA_LIMPIA_TRAS_CERRAR" in proc.stdout

    @pytest.mark.asyncio
    async def test_esperar_workers_abandonados_no_fuga_hilo_en_executor_por_defecto_tras_timeout(self) -> None:
        """Un timeout de esperar_workers_abandonados no deja tareas colgadas en el pool por defecto ni hilos non-daemon."""
        import concurrent.futures.thread as cf_thread

        sender = _crear_sender_simulado()
        coord = CoordinadorTelegramGoldenMaster(sender=sender, operador_autorizado=OPERADOR, drain_timeout=0.05)
        loop = asyncio.get_running_loop()
        en_worker = asyncio.Event()
        soltar = threading.Event()
        terminado = asyncio.Event()

        def _trabajo_lento() -> str:
            loop.call_soon_threadsafe(en_worker.set)
            try:
                assert soltar.wait(timeout=10.0)
                return "ok"
            finally:
                loop.call_soon_threadsafe(terminado.set)

        tarea = coord._lanzar_tarea(coord._ejecutar_en_worker(_trabajo_lento))
        try:
            await asyncio.wait_for(en_worker.wait(), timeout=5.0)
            await asyncio.wait_for(coord.cerrar(), timeout=2.0)

            ok_timeout = await coord.esperar_workers_abandonados(timeout=0.03)
            assert ok_timeout is False
            hilos_gm = [t for t in threading.enumerate() if t.name.startswith("skyclaw-gm-hitl")]
            assert len(hilos_gm) == 1
            assert hilos_gm[0].daemon is True
            assert all(not t.name.startswith("skyclaw-gm-hitl") for t in cf_thread._threads_queues)
            # El executor por defecto de asyncio no queda bloqueado esperando executor.shutdown(wait=True).
            assert await asyncio.wait_for(asyncio.to_thread(lambda: "libre"), timeout=1.0) == "libre"

            soltar.set()
            await asyncio.wait_for(terminado.wait(), timeout=5.0)
            await asyncio.gather(tarea, return_exceptions=True)
            assert await coord.esperar_workers_abandonados(timeout=5.0) is True
            assert coord._executors_abandonados == []
        finally:
            soltar.set()
            if not tarea.done():
                await asyncio.gather(tarea, return_exceptions=True)
            await coord.esperar_workers_abandonados(timeout=5.0)
