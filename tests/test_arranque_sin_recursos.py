"""Falta un recurso de la sesión → corte con motivo claro, nunca un ``None`` que viaja hacia adentro.

Salió de tipar el arranque (T-12): cada caso es un ``X | None`` que llegaba a un consumidor que exige ``X``.
La familia son los lugares que arman piezas con la red, la base, el router o la coordinación de ``AppContext``:
el arranque completo, la etapa 9, el modo Telegram, la recarga de Telegram desde Ajustes y el chat de la GUI.
"""

from __future__ import annotations

import logging
import pathlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.comms.frontend_bridge import FrontendBridge
from sky_claw.app.comms.interface import InterfaceAgent
from sky_claw.app.gui import _bootloader
from sky_claw.app.gui.gui_event_adapter import EventType
from sky_claw.app.modes import telegram_mode
from sky_claw.app_context import AppContext


def _contexto(tmp_path: pathlib.Path) -> AppContext:
    """``AppContext`` con las fases previas a ``start_full`` anuladas y todos los recursos simulados."""
    instancia = tmp_path / "MO2"
    descargas = tmp_path / "staging"
    instancia.mkdir()
    descargas.mkdir()
    ctx = AppContext(
        SimpleNamespace(
            db_path=str(tmp_path / "test.db"),
            mo2_root=instancia,
            staging_dir=descargas,
            provider="ollama",
            operator_chat_id=None,
            loot_exe=None,
            install_dir=None,
            mode="cli",
        )
    )
    ctx.config_path = tmp_path / "config.toml"
    ctx._resolve_config_path = MagicMock()
    ctx._migrate_legacy_json = MagicMock()
    ctx.network.initialize = AsyncMock()
    ctx.network.close = AsyncMock()
    ctx.network.gateway = MagicMock()
    ctx.network.session = MagicMock()
    ctx.database.initialize = AsyncMock()
    ctx.database.close = AsyncMock()
    ctx.database.registry = MagicMock()
    ctx.database.registry.is_empty = AsyncMock(return_value=False)
    return ctx


@pytest.mark.parametrize(
    ("duenio", "recurso", "motivo"),
    [
        ("network", "gateway", "red"),
        ("network", "session", "red"),
        ("database", "registry", "base de mods"),
    ],
)
async def test_el_arranque_se_corta_con_motivo_si_falta_un_recurso(
    tmp_path: pathlib.Path, duenio: str, recurso: str, motivo: str
) -> None:
    ctx = _contexto(tmp_path)
    setattr(getattr(ctx, duenio), recurso, None)

    try:
        with pytest.raises(RuntimeError, match=motivo):
            await ctx.start_full()
        assert ctx.router is None
        assert ctx.sync_engine is None
    finally:
        await ctx.stop()


async def test_etapa9_sin_coordinacion_queda_sin_configurar_y_lo_dice(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Hermano de ``_autoridad_temporal_para_recovery_externo``, que ya trataba la falta de coordinación.

    Antes se llamaba al resolver con ``None`` y el ``AttributeError`` salía como un fallo inesperado con traza.
    """
    ctx = AppContext(SimpleNamespace(db_path=tmp_path / "app.db"))
    juego = tmp_path / "Skyrim"
    mods = tmp_path / "MO2" / "mods"
    juego.mkdir()
    mods.mkdir(parents=True)
    mo2 = SimpleNamespace(data_root=tmp_path / "MO2", mods_dir=mods, install_root=tmp_path / "MO2")

    assert ctx.stage9_coordination is None
    with caplog.at_level(logging.INFO, logger="sky_claw"):
        workspace = await ctx._resolver_workspace_de_dyndolod(
            local_cfg=SimpleNamespace(external_work_root=str(tmp_path / "trabajo")), game=juego, mo2=mo2
        )

    assert workspace is None
    avisos = [r for r in caplog.records if "coordinación de etapa 9" in r.getMessage()]
    assert [r.levelno for r in avisos] == [logging.WARNING]
    assert not [r for r in caplog.records if r.exc_info]
    assert not (tmp_path / "trabajo").exists()


@pytest.mark.parametrize("falta", ["router", "session", "network.gateway"])
async def test_el_modo_telegram_nombra_lo_que_falta(falta: str) -> None:
    recursos = {"router": MagicMock(), "session": MagicMock(), "network.gateway": MagicMock(), falta: None}
    ctx = SimpleNamespace(
        router=recursos["router"],
        session=recursos["session"],
        network=SimpleNamespace(gateway=recursos["network.gateway"]),
        sender=MagicMock(),
    )

    with pytest.raises(RuntimeError, match=rf"components: {falta}$"):
        await telegram_mode._run_telegram(ctx, "127.0.0.1", 0)


@pytest.mark.parametrize("falta", ["router", "session", "gateway"])
async def test_recargar_telegram_sin_un_recurso_no_toca_lo_que_anda(falta: str) -> None:
    """Hermano de ``_run_telegram``: sin router, cada mensaje recibido terminaba en error y el bot parecía vivo.

    Se comprueba antes de detener el polling viejo: devolver ``False`` ya hace que Ajustes avise «token guardado,
    reinicia para activar».
    """
    recursos = {"router": MagicMock(), "session": MagicMock(), "gateway": MagicMock(), falta: None}
    polling = MagicMock(stop=AsyncMock())
    sender = MagicMock()
    ctx = SimpleNamespace(
        router=recursos["router"],
        session=recursos["session"],
        network=SimpleNamespace(gateway=recursos["gateway"]),
        polling=polling,
        sender=sender,
    )
    puente = FrontendBridge(router=MagicMock(), session=MagicMock(), config=MagicMock(), app_context=ctx)

    assert await puente._reload_telegram("123:ABC", "55501") is False

    polling.stop.assert_not_awaited()
    assert ctx.polling is polling
    assert ctx.sender is sender


@pytest.mark.parametrize("falta", ["router", "session"])
async def test_el_chat_de_la_gui_sin_asistente_lo_dice_en_criollo(monkeypatch: pytest.MonkeyPatch, falta: str) -> None:
    """El loop sólo miraba el router («Router no inicializado») y dejaba pasar la sesión en ``None``.

    Ahora el chequeo vive en un solo lugar, cubre los dos recursos y no nombra piezas internas.
    """
    publicados: list = []
    monkeypatch.setattr(_bootloader.gui_event_bus, "publish", publicados.append)
    router = MagicMock(chat=AsyncMock(return_value="hola"))
    recursos = {"router": router, "session": MagicMock(), falta: None}

    await _bootloader._dispatch_chat_to_router(SimpleNamespace(**recursos), "hola")

    (evento,) = publicados
    assert evento.type is EventType.LLM_RESPONSE
    assert "asistente" in evento.data["response"]
    assert "Error" not in evento.data["response"]
    router.chat.assert_not_awaited()


async def test_escuchar_al_gateway_sin_conexion_es_un_enlace_caido() -> None:
    """``connect()`` atrapa ``OSError`` y reintenta con espera: un ``TypeError`` tumbaba el TaskGroup del supervisor."""
    agente = InterfaceAgent(gateway_url="ws://127.0.0.1:18789")

    with pytest.raises(ConnectionError, match="Gateway"):
        await agente._listen_to_gateway()
